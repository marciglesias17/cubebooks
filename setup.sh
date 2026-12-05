#!/usr/bin/env bash
# CubeBooks quick start: writes .env with fresh random secrets and, with --up,
# starts the stack. Works on Linux and macOS (bash 3.2, no python needed).
#
#   ./setup.sh                 ask a couple of questions, write .env
#   ./setup.sh --yes --up      no questions: local install on :8080, then start
#   ./setup.sh --domain books.example.com --email me@example.com --up
#
# Options (each also reads the environment variable in brackets):
#   --domain NAME   serve https://NAME with automatic TLS [DOMAIN]
#   --email ADDR    admin e-mail                          [ADMIN_EMAIL]
#   --port N        local mode: HTTP port 1-65535, default 8080 [HTTP_PORT]
#                   (the unused HTTPS port published is N+363, or N-363 above 65172)
#   --yes           do not ask anything, use defaults
#   --up            run "docker compose up -d" and wait for the web: it pulls
#                   the published images, or builds them if they are not available
#   --build         with --up, always build the images locally
#   --demo          also load demo data (implies --up)
#   --force         replace an existing .env (the old one is saved first)
set -eu

cd "$(dirname "$0")"

DOMAIN="${DOMAIN:-}"
EMAIL="${ADMIN_EMAIL:-}"
PORT="${HTTP_PORT:-}"
YES=0
UP=0
BUILD=0
DEMO=0
FORCE=0

usage() { sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:?--domain needs a value}"; shift ;;
    --email)  EMAIL="${2:?--email needs a value}"; shift ;;
    --port)   PORT="${2:?--port needs a value}"; shift ;;
    --yes|-y) YES=1 ;;
    --up)     UP=1 ;;
    --build)  BUILD=1; UP=1 ;;
    --demo)   DEMO=1; UP=1 ;;
    --force)  FORCE=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# Not a terminal (pipe, CI): nobody can answer.
[ -t 0 ] || YES=1

if [ -e .env ]; then
  if [ "$FORCE" -ne 1 ]; then
    echo ".env already exists, leaving it alone."
    echo "To start the stack with it:  docker compose up -d"
    echo "To generate a new one:       ./setup.sh --force (the old one is saved first)"
    exit 0
  fi
  BACKUP=".env.bak-$(date +%Y%m%d-%H%M%S)"
  cp -p .env "$BACKUP"
  chmod 600 "$BACKUP"
  echo "Old .env saved as $BACKUP"
  echo "WARNING: CONFIG_MASTER_KEY encrypts credentials stored in the database."
  echo "         If the old stack has data, keep the old key and passwords from $BACKUP:"
  echo "         the database volume was initialised with them and will not accept new ones"
  echo "         (or wipe it with: docker compose down -v)."
  echo
fi

ask() { # ask "question" "default" -> prints the answer
  local answer=""
  if [ "$YES" -eq 1 ]; then
    printf '%s' "$2"
    return
  fi
  read -r -p "$1 [$2] " answer || true
  printf '%s' "${answer:-$2}"
}

if [ -z "$DOMAIN" ] && [ "$YES" -ne 1 ]; then
  echo "CubeBooks can run on this computer (http://localhost, no domain needed)"
  echo "or on a server with a domain name (automatic HTTPS)."
  read -r -p "Domain name, or empty for a local install: " DOMAIN || true
fi

DOMAIN="$(printf '%s' "$DOMAIN" | tr '[:upper:]' '[:lower:]' | sed 's#^https\{0,1\}://##; s#/.*$##')"

if [ -n "$DOMAIN" ]; then
  MODE=domain
else
  MODE=local
  PORT="$(ask "HTTP port" "${PORT:-8080}")"
  case "$PORT" in
    ''|*[!0-9]*) echo "Invalid port: $PORT" >&2; exit 2 ;;
  esac
  PORT=$((10#$PORT)) # "08080" is 8080, not octal
  if [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
    echo "Invalid port: $PORT (use 1-65535)" >&2
    exit 2
  fi
  # Published by Caddy but unused in local mode; keep it a valid port.
  if [ "$((PORT + 363))" -le 65535 ]; then HTTPS_PORT=$((PORT + 363)); else HTTPS_PORT=$((PORT - 363)); fi
  if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
    echo "WARNING: port $PORT is already in use on this machine; pick another with --port." >&2
  fi
fi

EMAIL="${EMAIL:-$(ask "Admin e-mail" "admin@example.com")}"
case "$EMAIL" in
  *?@?*.?*) ;;
  *) echo "Invalid e-mail: $EMAIL" >&2; exit 2 ;;
esac

# --- random secrets ----------------------------------------------------------
rand_hex() { # rand_hex BYTES
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "$1"
  else
    LC_ALL=C tr -dc 'a-f0-9' </dev/urandom | head -c "$(($1 * 2))"
  fi
}
rand_alnum() { # rand_alnum LENGTH (no $ # quotes or backslashes: safe in .env)
  LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "$1"
}
fernet_key() { # 32 random bytes, url-safe base64 (what cryptography's Fernet expects)
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 32 | tr -d '\n' | tr '+/' '-_'
  else
    head -c 32 /dev/urandom | base64 | tr -d '\n' | tr '+/' '-_'
  fi
}

MYSQL_PASSWORD="$(rand_hex 16)"
MYSQL_ROOT_PASSWORD="$(rand_hex 16)"
SECRET_KEY="$(rand_hex 32)"
CONFIG_MASTER_KEY="$(fernet_key)"
ADMIN_PASSWORD="$(rand_alnum 24)"

if [ "$MODE" = domain ]; then
  PUBLIC_URL="https://$DOMAIN"
else
  PUBLIC_URL="http://localhost:$PORT"
fi

umask 077
{
  echo "# Written by setup.sh on $(date +%Y-%m-%d). See .env.example for every option."
  echo "PUBLIC_URL=$PUBLIC_URL"
  echo "CUBEBOOKS_VERSION=latest"
  if [ "$MODE" = domain ]; then
    echo "DOMAIN=$DOMAIN"
  else
    echo "# Local install: plain HTTP, no domain. HTTPS_PORT is published but unused."
    echo "DOMAIN=localhost"
    echo "SITE_ADDRESS=:80"
    echo "HTTP_PORT=$PORT"
    echo "HTTPS_PORT=$HTTPS_PORT"
  fi
  echo
  echo "MYSQL_PASSWORD=$MYSQL_PASSWORD"
  echo "MYSQL_ROOT_PASSWORD=$MYSQL_ROOT_PASSWORD"
  echo "SECRET_KEY=$SECRET_KEY"
  echo "CONFIG_MASTER_KEY=$CONFIG_MASTER_KEY"
  echo
  echo "ADMIN_EMAIL=$EMAIL"
  echo "ADMIN_PASSWORD=$ADMIN_PASSWORD"
} > .env
chmod 600 .env

cat <<EOF

.env written (readable only by you).

  URL:       $PUBLIC_URL
  Email:     $EMAIL
  Password:  $ADMIN_PASSWORD

Save CONFIG_MASTER_KEY somewhere safe, apart from this machine's backups:
without it the credentials stored encrypted in the database cannot be recovered.

  CONFIG_MASTER_KEY=$CONFIG_MASTER_KEY

EOF

if [ "$MODE" = domain ]; then
  echo "Point the DNS of $DOMAIN to this server and keep ports 80 and 443 open:"
  echo "Caddy requests the TLS certificate by itself on first start."
  echo
fi

if [ "$UP" -ne 1 ]; then
  echo "Start it with:  docker compose up -d"
  exit 0
fi

# --- start and wait ----------------------------------------------------------
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 not found: install Docker and run 'docker compose up -d'." >&2
  exit 1
fi

START=$(date +%s)
echo "Starting (downloads the images, or builds them if they are not published; the first time takes a few minutes)..."
if [ "$BUILD" -eq 1 ]; then
  docker compose up -d --build
else
  docker compose up -d
fi

echo "Waiting for the web to answer..."
i=0
while [ "$i" -lt 120 ]; do
  if docker compose exec -T api python -c \
    "import urllib.request; urllib.request.urlopen('http://web:3000/login', timeout=5)" \
    >/dev/null 2>&1; then
    echo "CubeBooks is up after $(($(date +%s) - START))s: $PUBLIC_URL"
    if [ "$DEMO" -eq 1 ]; then
      echo "Loading demo data..."
      docker compose exec -T api python scripts/seed_demo.py
    fi
    exit 0
  fi
  if docker compose ps -a --format '{{.Service}} {{.ExitCode}}' 2>/dev/null | grep -q '^migrate [1-9]'; then
    echo "The database migration failed:  docker compose logs migrate" >&2
    exit 1
  fi
  i=$((i + 1))
  sleep 5
done

echo "The web did not answer in time. Check:  docker compose ps ; docker compose logs" >&2
exit 1
