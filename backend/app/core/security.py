"""Password hashing (argon2) and JWT access/refresh tokens."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import get_infra

_hasher = PasswordHasher()

TokenKind = Literal["access", "refresh"]


def hash_password(plain: str) -> str:
    return _hasher.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, plain)
    except VerifyMismatchError:
        return False


def create_token(user_id: uuid.UUID, role: str, kind: TokenKind) -> str:
    infra = get_infra()
    lifetime = (
        timedelta(minutes=infra.access_token_minutes)
        if kind == "access"
        else timedelta(days=infra.refresh_token_days)
    )
    payload = {
        "sub": str(user_id),
        "role": role,
        "kind": kind,
        "exp": datetime.now(UTC) + lifetime,
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, infra.secret_key, algorithm="HS256")


def decode_token(token: str, expected_kind: TokenKind) -> dict:
    payload = jwt.decode(token, get_infra().secret_key, algorithms=["HS256"])
    if payload.get("kind") != expected_kind:
        raise jwt.InvalidTokenError(f"expected a {expected_kind} token")
    return payload
