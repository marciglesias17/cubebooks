"""Cloudflare Turnstile server-side verification for the login bot-check.

Disabled (always passes) unless both CUBEBOOKS_TURNSTILE_SECRET and
CUBEBOOKS_TURNSTILE_SITEKEY are set, so dev and tests need no config. A secret
without a site key means the login page cannot show the widget, so enforcing
would lock everyone out: it is ignored with a warning instead. When enabled it
fails CLOSED — unlike the rate limiter, a
bot check that can't reach Cloudflare should reject rather than let bots in.
"""

import logging

import httpx

from app.core.config import get_infra

log = logging.getLogger(__name__)

_SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


async def verify_turnstile(token: str | None, remoteip: str | None = None) -> bool:
    infra = get_infra()
    secret = infra.turnstile_secret
    if not secret:
        return True  # verification disabled
    if not infra.turnstile_sitekey:
        log.warning(
            "CUBEBOOKS_TURNSTILE_SECRET is set but CUBEBOOKS_TURNSTILE_SITEKEY is "
            "not: the login page cannot render the widget, so the bot check is "
            "disabled. Set TURNSTILE_SITEKEY to enable it."
        )
        return True
    if not token:
        return False
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.post(
                _SITEVERIFY,
                data={
                    "secret": secret,
                    "response": token,
                    **({"remoteip": remoteip} if remoteip else {}),
                },
            )
        return bool(resp.json().get("success"))
    except Exception:
        return False  # fail closed
