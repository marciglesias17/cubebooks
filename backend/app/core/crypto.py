"""Fernet encryption for business credentials stored in the database.

Secrets (IMAP, SMTP, integration API keys) are encrypted with
CUBEBOOKS_CONFIG_MASTER_KEY and are write-only towards the frontend.
"""

import base64
import hashlib

from cryptography.fernet import Fernet

from app.core.config import get_infra

_fernet: Fernet | None = None


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        key = get_infra().config_master_key
        if not key:
            if get_infra().environment == "prod":
                raise RuntimeError("CUBEBOOKS_CONFIG_MASTER_KEY is mandatory in production")
            # dev: derive a key from secret_key so the app can boot without setup
            key = base64.urlsafe_b64encode(
                hashlib.sha256(get_infra().secret_key.encode()).digest()
            ).decode()
        _fernet = Fernet(key)
    return _fernet


def encrypt_secret(plain: str) -> str:
    return _get_fernet().encrypt(plain.encode()).decode()


def decrypt_secret(token: str) -> str:
    return _get_fernet().decrypt(token.encode()).decode()


MASKED = "••••••••"
