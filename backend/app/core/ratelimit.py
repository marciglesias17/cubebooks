"""Lightweight per-IP rate limiting for abuse-prone endpoints.

A fixed-window counter in Redis (the same instance the worker uses). Fails OPEN:
if Redis is unavailable the request is allowed rather than locking users out.
Attach as a dependency, e.g. `_: None = Depends(rate_limit("login", 10, 300))`.
"""

from fastapi import Depends, HTTPException, Request

from app.core.deps import get_redis


def client_ip(request: Request) -> str:
    """The trustworthy client IP for this deployment.

    Caddy appends the real peer to X-Forwarded-For, so the LAST hop is the
    trustworthy client IP (a client-supplied prefix cannot forge it). Public,
    because the contracts module records this on signatures as legal evidence —
    a second implementation is how you end up storing a spoofed address.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


_client_ip = client_ip  # legacy alias


def rate_limit(name: str, limit: int, window_seconds: int):
    """Dependency factory: at most `limit` requests per `window_seconds` per IP
    for the bucket `name`. Returns 429 when exceeded."""

    async def _dependency(request: Request, redis=Depends(get_redis)) -> None:
        key = f"rl:{name}:{_client_ip(request)}"
        try:
            count = await redis.incr(key)
            if count == 1:
                await redis.expire(key, window_seconds)
        except Exception:
            return  # Redis down: fail open, don't block legitimate traffic.
        if count > limit:
            raise HTTPException(
                status_code=429,
                detail="Too many requests, please slow down and try again later.",
            )

    return _dependency
