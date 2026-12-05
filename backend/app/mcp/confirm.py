"""Preview → confirm, for operations that cannot be undone.

Issuing an invoice consumes a number from a fiscal series and that number is
never coming back; sending one puts a PDF in a customer's inbox; a journal entry
stays in the books forever. MCP has a `destructiveHint` annotation for this, but
it only *suggests* the client should ask — and whether it asks is the client's
choice, not ours. For accounting we make the round trip mandatory.

A dangerous tool called without `confirmation_token` writes nothing: it returns
a preview of exactly what would happen plus a token. The model shows the preview,
the human says yes, and the same call is repeated with the token.

The token is bound to the arguments, so a confirmation obtained for one invoice
cannot be spent on another, and it is single-use so a retry loop cannot fire the
operation twice.
"""

import hashlib
import json
import secrets
from typing import Any

from app.core.deps import get_redis
from app.mcp.registry import ToolContext

TTL_SECONDS = 300
_PREFIX = "mcp:confirm:"


def _fingerprint(
    ctx: ToolContext,
    tool_name: str,
    args: dict[str, Any],
    state: Any = None,
) -> str:
    """What the token is bound to.

    `confirmation_token` itself is excluded — it is not part of the operation —
    and `json.dumps(sort_keys=True)` canonicalizes nested dicts, so an argument
    object that serializes in a different order still matches. Lists keep their
    order on purpose: the order of invoice lines is semantic, and changing it
    *should* invalidate the approval. The organization and the user are in here
    too, so a token issued against one set of books is not spendable elsewhere.

    `state` is the part that is easy to leave out and shouldn't be. Binding the
    arguments alone means the human approves a preview saying "total 1.234,56,
    estado borrador" while the token only commits to an invoice id — and the
    document can change inside the five-minute window. Whatever the preview
    *showed* the user goes in here, so a document that moved underneath
    invalidates the approval instead of quietly executing against new facts.
    """
    material = {
        "tool": tool_name,
        "org": str(ctx.organization_id),
        "user": str(ctx.current_user.id),
        "args": {k: v for k, v in args.items() if k != "confirmation_token"},
        "state": state,
    }
    blob = json.dumps(material, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


async def issue(
    ctx: ToolContext,
    tool_name: str,
    args: dict[str, Any],
    preview: Any,
    state: Any = None,
) -> dict:
    """Record a pending confirmation and return the preview payload.

    A Redis failure is raised, not swallowed: handing back a token that was
    never stored would produce a confirmation the user grants and the system
    then rejects, which reads as the operation having failed for no reason.
    """
    token = secrets.token_urlsafe(24)
    redis = get_redis()
    try:
        await redis.setex(
            f"{_PREFIX}{token}", TTL_SECONDS, _fingerprint(ctx, tool_name, args, state)
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the model as a tool error
        raise ValueError(
            "No se pudo preparar la confirmación (almacén temporal no disponible). "
            "No se ha modificado nada; reinténtalo en un momento."
        ) from exc
    return {
        "status": "confirmation_required",
        "preview": preview,
        "confirmation_token": token,
        "expires_in_seconds": TTL_SECONDS,
        "instructions": (
            "Nada se ha modificado todavía. Muestra esta previsualización al usuario, espera su "
            "aprobación explícita y repite EXACTAMENTE la misma llamada añadiendo "
            "`confirmation_token`. No inventes el token ni reutilices uno anterior."
        ),
    }


class StaleConfirmation(ValueError):
    """The token does not match this call. Surfaced to the model so it re-asks
    rather than retrying blindly."""


async def consume(
    ctx: ToolContext,
    tool_name: str,
    args: dict[str, Any],
    token: str,
    state: Any = None,
) -> None:
    """Spend a confirmation token, or raise.

    Deleted before the operation runs, not after: if the tool then fails, the
    model has to ask the human again rather than being able to re-fire a
    half-completed irreversible action on retry.
    """
    redis = get_redis()
    key = f"{_PREFIX}{token}"
    try:
        # GETDEL, not GET-then-DELETE: the read and the delete must be one
        # atomic step. With them apart, two concurrent calls carrying the same
        # token both read it, both match, and both proceed — the second delete
        # is a no-op. For `invoice_issue` that means two sessions each taking a
        # different number from the series and one of them ending up burnt with
        # no document behind it: a permanent hole in a fiscal sequence, which is
        # the exact damage this module exists to prevent.
        #
        # The fallback lives inside this same `try` on purpose: raised from a
        # sibling `except` it would escape the handler below and surface as a
        # generic internal error instead of the fail-closed message.
        getdel = getattr(redis, "getdel", None)
        if getdel is not None:
            stored = await getdel(key)
        else:  # client without GETDEL: degrade, keeping the failure mode
            stored = await redis.get(key)
            if stored is not None:
                await redis.delete(key)
    except Exception as exc:  # noqa: BLE001
        # **Fails closed**, unlike the rate limiter, which fails open on the same
        # outage. There the cost of a Redis blip is a request that should have
        # been throttled; here it would be an invoice issued, an email sent or a
        # journal entry posted with nobody having approved it.
        raise StaleConfirmation(
            "No se pudo verificar la confirmación (almacén temporal no disponible). "
            "La operación NO se ha ejecutado."
        ) from exc
    if stored is None:
        raise StaleConfirmation(
            "El token de confirmación no existe o ha caducado (son 5 minutos). "
            "Vuelve a llamar sin token para obtener una previsualización nueva."
        )
    if isinstance(stored, bytes):
        stored = stored.decode()
    if stored != _fingerprint(ctx, tool_name, args, state):
        # The token is already gone (GETDEL consumed it) and it is NOT put back.
        # A token presented against the wrong call is either a mistake or an
        # attempt to spend a confirmation on something the human did not see;
        # neither deserves a second try, and re-issuing a preview is one cheap
        # call away.
        raise StaleConfirmation(
            "Este token de confirmación se emitió para una operación distinta. "
            "Vuelve a llamar sin token para obtener la previsualización de ESTA."
        )
