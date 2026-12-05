"""One-time recovery codes for two-factor authentication.

Deliberately NOT tenant-scoped, for two reasons: they are consumed from
/auth/login, which runs before any organization is in context (the tenant
listener would inject a WHERE and the INSERT default would raise), and a user
may belong to several organizations while the second factor is one per account.

Only the argon2 hash is stored — the plaintext is shown to the user once, at
generation time, and is unrecoverable afterwards.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin


class UserTotpRecoveryCode(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "user_totp_recovery_codes"

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id"), nullable=False, index=True
    )
    # argon2 hashes are 97 chars; String(255) matches users.password_hash.
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # Single-use: set on consumption; a non-null value spends the code.
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
