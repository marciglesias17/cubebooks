#!/usr/bin/env bash
# Create the next Alembic migration from the difference between the models and
# the current head. Uses a throwaway SQLite DB: no Docker, no real database.
#
#   backend/scripts/new_migration.sh "add invoice notes"
set -euo pipefail

if [ $# -ne 1 ] || [ -z "$1" ]; then
  echo "Usage: $0 \"migration message\"" >&2
  exit 2
fi

cd "$(dirname "$0")/.."

last=$(ls alembic/versions/[0-9][0-9][0-9][0-9]_*.py | sed -E 's#.*/([0-9]{4})_.*#\1#' | sort | tail -1)
next=$(printf '%04d' $((10#$last + 1)))

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export CUBEBOOKS_DATABASE_URL="sqlite+aiosqlite:///$tmp/head.db"

uv run alembic upgrade head
uv run alembic revision --autogenerate --rev-id "$next" -m "$1"

echo
echo "Review the generated file in backend/alembic/versions/ (renames, defaults, existing data) and commit it."
