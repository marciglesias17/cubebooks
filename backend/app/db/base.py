"""Declarative base, GUID type (UUID v7 as BINARY(16)) and shared mixins.

Every table uses a UUID primary key. IDs are generated as UUIDv7
(time-ordered) to avoid InnoDB index fragmentation in MySQL.
Stored as BINARY(16) in MySQL; as 32-char hex in SQLite (dev/tests).
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CHAR, DateTime, TypeDecorator
from sqlalchemy.dialects.mysql import BINARY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from uuid6 import uuid7


class GUID(TypeDecorator):
    """Dialect-agnostic UUID: BINARY(16) on MySQL, CHAR(32) elsewhere."""

    impl = CHAR(32)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "mysql":
            return dialect.type_descriptor(BINARY(16))
        return dialect.type_descriptor(CHAR(32))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, uuid.UUID):
            value = uuid.UUID(str(value))
        return value.bytes if dialect.name == "mysql" else value.hex

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, bytes):
            return uuid.UUID(bytes=value)
        return uuid.UUID(hex=value)


def new_uuid() -> uuid.UUID:
    return uuid7()


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class UUIDPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=new_uuid)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )
