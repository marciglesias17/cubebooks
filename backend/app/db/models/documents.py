import uuid

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin, current_org


class Document(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Metadata of a stored binary. Content is content-addressed on disk/MinIO;
    the same bytes are never stored twice."""

    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("organization_id", "sha256", name="uq_documents_org_sha"),)

    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(255), nullable=False)
    mime: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))


class AuditLog(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_org_created", "organization_id", "created_at"),
        Index("ix_audit_entity", "entity"),
    )

    # Global events (logins, org creation) carry no organization
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), default=lambda: current_org(), index=True, nullable=True
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    entity: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    before: Mapped[dict | None] = mapped_column(JSON)
    after: Mapped[dict | None] = mapped_column(JSON)
