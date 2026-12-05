"""Housekeeping for the OAuth flow tables.

Two of the endpoints that write here are anonymous by design — `/authorize`
records a pending request per call, `/register` records a client per call — and
nothing else ever deletes those rows. Left alone they only grow: scanners,
abandoned consent screens, and clients registered by someone who then changed
their mind. The rate limits bound the *rate*, not the total, and they fail open
when Redis is down, so during an incident there is no bound at all.

Deliberately conservative about what it considers disposable:

* An authorization request is deleted only well after it expired. A decided one
  is kept for the same window, because it is the record of what a user approved
  and the grant it produced points back at nothing else.
* An anonymous client is deleted only if it has no owner, no grant has ever been
  issued under it, and it has never been used. A client someone registered and
  then authorized is not garbage; a client that sat unused for a month is.
"""

import logging
from datetime import timedelta

from sqlalchemy import delete, func, select

from app.db.base import utcnow
from app.db.models.oauth import OAuthAuthorizationRequest, OAuthClient, OAuthGrant
from app.db.session import async_session

logger = logging.getLogger(__name__)

# How long an expired authorization request is kept before deletion. Its own TTL
# is 10 minutes; this grace exists so a support question about "the screen said
# it expired" can still be answered from the row.
REQUEST_GRACE = timedelta(days=2)

# How long an unused anonymous client is kept. Long enough that a client
# registered today and authorized next week survives.
CLIENT_GRACE = timedelta(days=30)


async def purge_oauth_flow_rows() -> str:
    """Delete expired authorization requests and unused anonymous clients.

    Not tenant-scoped: these tables have no `TenantMixin` and the rows are not
    owned by an organization, so this runs once globally rather than per-org.
    """
    now = utcnow()
    async with async_session() as db:
        requests = await db.execute(
            delete(OAuthAuthorizationRequest).where(
                OAuthAuthorizationRequest.expires_at < now - REQUEST_GRACE
            )
        )

        # Anonymous, never granted, never used, and old enough. The NOT IN over
        # grants is the important half: a client with any grant — live or
        # revoked — is part of someone's history and stays.
        granted = select(OAuthGrant.client_id).distinct()
        clients = await db.execute(
            delete(OAuthClient).where(
                OAuthClient.owner_user_id.is_(None),
                OAuthClient.last_used_at.is_(None),
                OAuthClient.created_at < now - CLIENT_GRACE,
                OAuthClient.client_id.notin_(granted),
            )
        )
        await db.commit()

    removed_requests = requests.rowcount or 0
    removed_clients = clients.rowcount or 0
    if removed_requests or removed_clients:
        logger.info(
            "oauth.purge requests=%s clients=%s", removed_requests, removed_clients
        )
    return f"oauth purge: {removed_requests} solicitudes, {removed_clients} clientes"


async def oauth_flow_row_counts() -> dict[str, int]:
    """Current sizes, for the test and for anyone debugging growth."""
    async with async_session() as db:
        requests = (
            await db.execute(select(func.count()).select_from(OAuthAuthorizationRequest))
        ).scalar() or 0
        clients = (
            await db.execute(select(func.count()).select_from(OAuthClient))
        ).scalar() or 0
    return {"requests": requests, "clients": clients}
