import uuid
from typing import Any

from pydantic import BaseModel, field_validator

from app.db.models.settings import EmailTemplateKind, ImapAuthKind


def _normalize_aliases(value: list[str] | None) -> list[str]:
    """Lowercase, strip and drop empties; preserves order without duplicates."""
    if not value:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        alias = (item or "").strip().lower()
        if alias and alias not in seen:
            seen.add(alias)
            out.append(alias)
    return out


class SettingOut(BaseModel):
    key: str
    value: dict[str, Any]


class SmtpAccountIn(BaseModel):
    name: str
    host: str
    port: int = 587
    use_tls: bool = True
    username: str
    password: str | None = None   # write-only; None on update = keep current
    from_addr: str
    reply_to: str | None = None
    is_default: bool = False
    active: bool = True


class SmtpAccountOut(BaseModel):
    id: uuid.UUID
    name: str
    host: str
    port: int
    use_tls: bool
    username: str
    password: str        # always masked
    from_addr: str
    reply_to: str | None
    is_default: bool
    active: bool


class ImapAccountIn(BaseModel):
    name: str
    host: str
    port: int = 993
    auth_kind: ImapAuthKind = ImapAuthKind.password
    username: str
    secret: str | None = None    # write-only
    folder_inbox: str = "INBOX"
    poll_seconds: int = 180
    active: bool = True
    invoice_aliases: list[str] = []

    @field_validator("invoice_aliases", mode="before")
    @classmethod
    def _clean_aliases(cls, value: list[str] | None) -> list[str]:
        return _normalize_aliases(value)


class ImapAccountOut(BaseModel):
    id: uuid.UUID
    name: str
    host: str
    port: int
    auth_kind: ImapAuthKind
    username: str
    secret: str          # always masked
    folder_inbox: str
    poll_seconds: int
    active: bool
    invoice_aliases: list[str] = []


class PdfTemplateIn(BaseModel):
    name: str
    html: str
    css: str = ""
    is_default: bool = False
    active: bool = True


class PdfTemplateOut(PdfTemplateIn):
    id: uuid.UUID
    version: int


class EmailTemplateIn(BaseModel):
    kind: EmailTemplateKind
    language: str = "es"
    subject: str
    body_html: str
    is_default: bool = False


class EmailTemplateOut(EmailTemplateIn):
    id: uuid.UUID


class FeatureFlagOut(BaseModel):
    key: str
    enabled: bool
    config: dict | None = None
