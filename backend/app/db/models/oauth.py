"""OAuth 2.1 authorization-server tables, for MCP clients.

Deliberately **not** tenant-scoped — same precedent as `Invitation`, which also
carries an explicit `organization_id` without `TenantMixin`. Two reasons, and
the second is fatal rather than merely awkward:

1. The row that authenticates a request cannot itself be filtered by the tenant
   context, because there is no tenant context until it has been read.
2. `TenantMixin.organization_id` defaults to `require_current_org()`, which
   raises outside a request. The authorization endpoints run before any
   organization is chosen — picking one is part of consenting.

Three tables, mirroring the three stages of the flow: a registered client, a
pending authorization request, and the live grant that comes out of it.
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin


class OAuthClient(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An application that may ask for access on a user's behalf.

    `client_id` is a separate opaque column rather than the UUID primary key:
    it is handed to third parties and appears in URLs, so it should not leak the
    time-ordered structure of a UUIDv7 nor be confusable with an internal id.

    No client secret, ever. Every client here is public and authenticates with
    PKCE; a secret in a CLI's config directory protects nothing.
    """

    __tablename__ = "oauth_clients"

    client_id: Mapped[str] = mapped_column(String(43), unique=True, nullable=False, index=True)
    client_name: Mapped[str] = mapped_column(String(120), nullable=False)
    client_uri: Mapped[str | None] = mapped_column(String(500))
    redirect_uris: Mapped[list] = mapped_column(JSON, nullable=False)
    # "Verified" badge on the consent screen: it means we put this row here.
    # Never settable through any endpoint — a caller able to set it about itself
    # would forge the one honest signal that screen has.
    is_seeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # NULL for anonymous DCR registrations, which is why only loopback and
    # private-use redirect targets are allowed on that path.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    owner_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("organizations.id")
    )
    created_ip: Mapped[str | None] = mapped_column(String(45))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)


class OAuthAuthorizationRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A validated `/authorize` request waiting for the user's decision.

    Nothing is granted here. The row records what was *asked*, and after the
    consent screen answers, what was *approved* — the token endpoint reads the
    approved scopes from this row and never from the client's request, so a
    client cannot widen at exchange time what the user narrowed at consent time.
    """

    __tablename__ = "oauth_authorization_requests"

    handle: Mapped[str] = mapped_column(String(43), unique=True, nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(43), nullable=False, index=True)
    redirect_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False)
    state: Mapped[str | None] = mapped_column(String(500))
    code_challenge: Mapped[str] = mapped_column(String(128), nullable=False)
    code_challenge_method: Mapped[str] = mapped_column(String(10), nullable=False)
    resource: Mapped[str | None] = mapped_column(String(500))
    # The IP of the browser that consented. The token endpoint is hit by the
    # client's machine, so this is the only record of who actually approved.
    created_ip: Mapped[str | None] = mapped_column(String(45))
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Filled by the decision endpoint via an atomic conditional UPDATE.
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    approved: Mapped[bool | None] = mapped_column(Boolean)
    user_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("organizations.id")
    )
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime)


class OAuthGrant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A live authorization: this client may act for this user, in this
    organization, within these scopes — plus the token pair currently issued.

    Tokens live in the same row on purpose. A grant is what the customer sees as
    a connected application and revokes as one thing, and there is exactly one
    access/refresh pair in flight per grant, so a separate token table would add
    orphans and a join. Rotation is an UPDATE and revocation is one row, which
    is what makes revocation take effect on the assistant's next request.
    """

    __tablename__ = "oauth_grants"

    client_id: Mapped[str] = mapped_column(String(43), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id"), nullable=False, index=True
    )
    # Pinned to ONE organization, chosen at consent time. The whole isolation
    # model runs off the active organization, so an assistant must not be able
    # to hop between the user's organizations with the same token — and pinning
    # it here is what keeps the MCP from touching users.active_organization_id,
    # which belongs to the human's browser session.
    organization_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id"), nullable=False, index=True
    )
    scopes: Mapped[list] = mapped_column(JSON, nullable=False)
    # RFC 8707 resource indicator: the audience this grant was consented for, so
    # its token is not replayable against a different resource server.
    resource: Mapped[str | None] = mapped_column(String(500))

    access_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    access_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    refresh_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The hash the last rotation replaced. Without it, replaying a stolen
    # refresh token is indistinguishable from garbage — the lookup simply
    # misses — and RFC 9700 asks for the whole grant to die on reuse.
    previous_refresh_token_hash: Mapped[str | None] = mapped_column(String(64), index=True)

    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_used_ip: Mapped[str | None] = mapped_column(String(45))
