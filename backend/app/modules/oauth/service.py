"""Primitives of the OAuth 2.1 authorization server.

Each helper here carries an invariant the endpoints depend on. The comments say
which failure the rule prevents, because every one of them is a rule that reads
as excessive right up until it is the only thing standing between a phishing
page and someone's books.
"""

import base64
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import client_ip as _peer_ip
from app.db.base import utcnow
from app.db.models.oauth import OAuthAuthorizationRequest, OAuthClient


def client_ip(request) -> str | None:
    """Re-exported from `app.core.ratelimit` so this module has one answer.

    That implementation takes the LAST hop of `X-Forwarded-For`, because Caddy
    appends the real peer — taking the first entry would record whatever the
    caller put in the header. Recorded for display and audit only; nothing here
    authorizes on an IP.
    """
    value = _peer_ip(request)
    return value[:45] if value else None

# How long a pending authorization request survives before the consent screen
# must be reopened, and how long the code it mints is redeemable.
REQUEST_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=1)

MAX_REDIRECT_URIS = 5
MAX_CLIENTS_PER_USER = 10
MAX_SCOPES_PER_REQUEST = 60
# Must not exceed the String(500) of `oauth_authorization_requests.state`.
# Keep them in step: the test asserts the bound against the column itself.
MAX_STATE_LENGTH = 500

ACCESS_TOKEN_PREFIX = "cbk_oat_"
REFRESH_TOKEN_PREFIX = "cbk_ort_"

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Schemes that mean "the network". The private-use branch below is otherwise a
# catch-all: `ftp://collector.evil.tld/cb` would fall through it and classify as
# local, letting an anonymous caller register an unowned client pointing at a
# server they control. A denylist by necessity — a private-use scheme is by
# definition unregistered, so there is no list of them to allow, and what *can*
# be enumerated is the opposite. Over-include when adding.
NETWORK_SCHEMES = frozenset(
    {"http", "https", "ftp", "ftps", "ws", "wss", "gopher", "sftp", "smb", "nfs", "telnet"}
)

DANGEROUS_SCHEMES = frozenset({"javascript", "data", "vbscript", "blob", "about", "file"})

LOCAL = "local"
REMOTE = "remote"


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


def new_handle() -> str:
    """43 URL-safe characters, matching the String(43) columns."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256 hex of the whole token.

    Not argon2, deliberately: the secret is 256 bits from `secrets`, so there is
    no low-entropy guess to slow down, and a per-request KDF on a single event
    loop is 30 ms of blocking for nothing. The hash is indexed and unique, which
    is what makes token lookup one read.
    """
    return hashlib.sha256(token.encode()).hexdigest()


def mint_access_token() -> tuple[str, str]:
    token = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    return token, hash_token(token)


def mint_refresh_token() -> tuple[str, str]:
    token = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
    return token, hash_token(token)


def verify_pkce(verifier: str, challenge: str, method: str) -> bool:
    """S256 only. `plain` is not accepted and never was.

    Guarded against a malformed verifier: this runs on an unauthenticated
    endpoint, so an exception here is a 500 any caller can trigger.
    """
    if method != "S256" or not verifier or not challenge:
        return False
    try:
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
    except (UnicodeEncodeError, ValueError):
        return False
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return secrets.compare_digest(expected, challenge)


def redirect_uri_allowed(registered: object, presented: str) -> bool:
    """Exact match, compared as bytes.

    Not a prefix match, not a host match, not "starts with": every published
    redirect-URI attack starts with a comparison looser than this one.

    Bytes because `compare_digest` raises TypeError on a `str` holding
    non-ASCII, and both sides are attacker-reachable — a `redirect_uri` query
    parameter with an accent would be an unhandled 500, and a client that
    managed to register a non-ASCII URI would make *every* authorize call for
    that client 500 from inside the loop.
    """
    if not isinstance(registered, list):
        return False
    try:
        target = presented.encode("utf-8")
    except (UnicodeEncodeError, AttributeError):
        return False
    for entry in registered:
        if not isinstance(entry, str):
            continue
        if secrets.compare_digest(entry.encode("utf-8"), target):
            return True
    return False


# ---------------------------------------------------------------------------
# Redirect URI classification
# ---------------------------------------------------------------------------


def classify_redirect_uri(uri: str) -> tuple[str | None, str | None]:
    """Return `(target, error)` with exactly one of the two set.

    `urlparse` is guarded: `https://[::1/cb` raises on the unmatched bracket and
    this runs on an unauthenticated endpoint.
    """
    if not uri or len(uri) > 500:
        return None, "cada redirect_uri debe tener entre 1 y 500 caracteres"
    if "#" in uri:
        return None, "redirect_uris no puede contener un fragmento"
    if "*" in uri:
        return None, "redirect_uris no puede contener comodines"

    try:
        parsed = urlparse(uri)
    except ValueError:
        return None, "redirect_uri mal formada"

    scheme = (parsed.scheme or "").lower()
    if not scheme:
        return None, "redirect_uris debe ser una URI absoluta"
    if scheme in DANGEROUS_SCHEMES:
        return None, "esquema de redirect_uri no soportado"
    if "@" in (parsed.netloc or ""):
        return None, "redirect_uris no puede contener userinfo"

    host = (parsed.hostname or "").lower()

    if scheme in ("http", "https"):
        if not host:
            return None, "redirect_uris debe incluir un host"
        # Exact membership: `127.0.0.1.evil.tld` and `::ffff:127.0.0.1` classify
        # as remote, which is the direction that fails closed.
        if host in LOOPBACK_HOSTS:
            return LOCAL, None
        if scheme == "http":
            return None, "http en claro sólo se permite para redirect URIs de loopback"
        return REMOTE, None

    # A registered network scheme that is not http(s) is remote, never local.
    if scheme in NETWORK_SCHEMES:
        return REMOTE, None

    # Anything left is a private-use scheme (cursor://, vscode://): it resolves
    # on the machine of the person who consented and nowhere else.
    return LOCAL, None


def classify_redirect_uris(uris: list[str]) -> tuple[str | None, str | None]:
    """Classify a whole registration, letting the **strictest entry win**.

    A list mixing `http://localhost/cb` with `https://evil.tld/cb` must not be
    smuggled in under the local rule.
    """
    strictest = LOCAL
    for uri in uris:
        target, error = classify_redirect_uri(uri)
        if error is not None:
            return None, error
        if target == REMOTE:
            strictest = REMOTE
    return strictest, None


def redirect_needs_an_owner(uri: str) -> bool:
    """Whether this URI may only be used by a client registered to an account.

    Asks whether the URI is **positively local** and returns True for anything
    else, including a URI that cannot be classified at all. Written the other
    way round (`target == REMOTE`) it fails open on exactly the rows this exists
    for: a client registered before these shape rules can hold a `redirect_uri`
    with a fragment or a wildcard, that value still satisfies the exact-match
    comparison, and classifying it yields neither local nor remote — so the gate
    never fires.
    """
    target, error = classify_redirect_uri(uri)
    return error is not None or target != LOCAL


def client_may_target_remote(client: OAuthClient) -> bool:
    return client.owner_user_id is not None or bool(client.is_seeded)


def client_may_use_redirect(client: OAuthClient, uri: str) -> bool:
    return not redirect_needs_an_owner(uri) or client_may_target_remote(client)


def client_holds_an_unowned_remote_redirect(client: OAuthClient) -> bool:
    """Refresh-path version, which has no URI of its own to test.

    A grant records the client, not where its code went, so the question has to
    be asked of every redirect URI the client holds. Without this the owner rule
    stops at the front door: a grant minted before the rule existed could be
    refreshed forever while `/authorize` refused new ones.
    """
    if client_may_target_remote(client):
        return False
    uris = client.redirect_uris if isinstance(client.redirect_uris, list) else []
    return any(redirect_needs_an_owner(u) for u in uris if isinstance(u, str))


def validate_client_uri(uri: str | None) -> str | None:
    """Stricter than a redirect URI: this one is rendered as an href on the
    consent screen, on the dashboard's own origin. A `javascript:` value there
    would execute with the session cookie, on the very page about to grant
    access to the books."""
    if not uri:
        return None
    if len(uri) > 500:
        return "client_uri debe tener entre 1 y 500 caracteres"
    try:
        parsed = urlparse(uri)
    except ValueError:
        return "client_uri mal formada"
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if "@" in (parsed.netloc or ""):
        return "client_uri no puede contener userinfo"
    if scheme == "https" and host:
        return None
    if scheme == "http" and host in LOOPBACK_HOSTS:
        return None
    return "client_uri debe ser una URL https"


def redirect_host(uri: str) -> str:
    """The host shown on the consent screen. One of only two honest signals
    that screen has about who is asking — the other is `is_seeded`."""
    try:
        parsed = urlparse(uri)
    except ValueError:
        return uri[:80]
    if parsed.netloc:
        return parsed.netloc
    return (parsed.scheme or "") + ":" + (parsed.path or "")[:60]


def sanitize_display_text(value: str | None, limit: int = 120) -> str:
    """Strip control characters and bidi overrides from attacker-supplied text.

    The consent screen renders `client_name`, and a right-to-left override can
    make "…evil.tld" read as a name the user trusts.
    """
    if not value:
        return ""
    cleaned = "".join(
        ch for ch in value if ch.isprintable() and not ("‪" <= ch <= "‮")
    )
    return cleaned.strip()[:limit]


def contains_linkifiable_target(value: str) -> bool:
    """Whether the text holds something an email client would turn into a link.

    `client_name` reaches a mailbox as well as the consent screen: the alert
    sent when a grant is issued names the client. A client called
    "CubeBooks https://cubebooks-verify.example" would arrive as a live link
    inside a warning carrying our own domain, sent to the person just phished.
    Checked *after* sanitizing, because the sanitizer deletes exactly the
    characters that break a naive regex.
    """
    lowered = value.lower()
    if "://" in lowered or "www." in lowered:
        return True
    if "@" in lowered and "." in lowered.split("@")[-1]:
        return True
    return False


# ---------------------------------------------------------------------------
# Pending authorization requests
# ---------------------------------------------------------------------------


async def put_request(db: AsyncSession, **fields) -> OAuthAuthorizationRequest:
    row = OAuthAuthorizationRequest(
        handle=new_handle(), expires_at=utcnow() + REQUEST_TTL, **fields
    )
    db.add(row)
    return row


async def get_request(db: AsyncSession, handle: str) -> OAuthAuthorizationRequest | None:
    """Unexpired rows only. A decided-but-unexpired row is still returned, so
    the consent screen can render; the 409 comes from the decision endpoint."""
    stmt = select(OAuthAuthorizationRequest).where(
        OAuthAuthorizationRequest.handle == handle,
        OAuthAuthorizationRequest.expires_at > utcnow(),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def was_decided(db: AsyncSession, handle: str) -> bool:
    stmt = select(OAuthAuthorizationRequest.decided_at).where(
        OAuthAuthorizationRequest.handle == handle
    )
    decided = (await db.execute(stmt)).scalar_one_or_none()
    return decided is not None


async def claim_request(
    db: AsyncSession,
    handle: str,
    *,
    approved: bool,
    user_id: uuid.UUID,
    organization_id: uuid.UUID | None = None,
) -> bool:
    """Atomically claim an undecided request. False means someone else won.

    This conditional UPDATE — not the earlier `decided_at is None` read — is the
    guarantee. A deny racing an approve must not both be answered.
    """
    stmt = (
        update(OAuthAuthorizationRequest)
        .where(
            OAuthAuthorizationRequest.handle == handle,
            OAuthAuthorizationRequest.decided_at.is_(None),
            OAuthAuthorizationRequest.expires_at > utcnow(),
        )
        .values(
            decided_at=utcnow(),
            approved=approved,
            user_id=user_id,
            organization_id=organization_id,
        )
    )
    result = await db.execute(stmt)
    return (result.rowcount or 0) > 0


async def attach_code(db: AsyncSession, handle: str, code: str) -> None:
    stmt = (
        update(OAuthAuthorizationRequest)
        .where(OAuthAuthorizationRequest.handle == handle)
        .values(code_hash=hash_token(code), code_expires_at=utcnow() + CODE_TTL)
    )
    await db.execute(stmt)


async def consume_code(db: AsyncSession, code: str) -> OAuthAuthorizationRequest | None:
    """Atomic single-use redemption. None means invalid, expired or already used.

    The row is read after the conditional UPDATE claims it, so two concurrent
    exchanges of the same code cannot both proceed. The caller reports all three
    failure modes with one message: telling an attacker that their stolen code
    was the real one is the difference between a dead end and a lead.
    """
    digest = hash_token(code)
    now = utcnow()
    stmt = (
        update(OAuthAuthorizationRequest)
        .where(
            OAuthAuthorizationRequest.code_hash == digest,
            OAuthAuthorizationRequest.code_expires_at > now,
            OAuthAuthorizationRequest.approved.is_(True),
        )
        .values(code_expires_at=now - timedelta(seconds=1))
    )
    result = await db.execute(stmt)
    if (result.rowcount or 0) == 0:
        return None
    row = (
        await db.execute(
            select(OAuthAuthorizationRequest).where(
                OAuthAuthorizationRequest.code_hash == digest
            )
        )
    ).scalar_one_or_none()
    return row


def token_expiry(seconds: int) -> datetime:
    return utcnow() + timedelta(seconds=seconds)
