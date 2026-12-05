"""Anthropic-powered invoice extraction.

Uses native PDF input + structured outputs (messages.parse with a Pydantic
schema). The system prompt is a stable prefix (prompt-cache friendly); the
panel-configurable extra instructions are appended after it.
"""

import base64
from decimal import Decimal

import anthropic
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.errors import InvalidStateError
from app.core.settings_service import AISettings, get_setting
from app.db.base import utcnow
from app.db.models.ai import AIJob, AIJobKind, AIJobStatus


class ExtractedLine(BaseModel):
    description: str
    quantity: float | None = None
    unit_price: float | None = None
    total: float


class InvoiceExtraction(BaseModel):
    is_invoice: bool
    supplier_name: str | None = None
    supplier_tax_id: str | None = None
    supplier_iban: str | None = None
    supplier_email: str | None = None
    invoice_number: str | None = None
    issue_date: str | None = None      # ISO yyyy-mm-dd
    due_date: str | None = None
    currency: str | None = None
    subtotal: float | None = None
    tax_amount: float | None = None
    tax_rate: float | None = None
    total: float | None = None
    lines: list[ExtractedLine] = []
    suggested_category: str | None = None
    human_summary: str | None = None   # one-line description for the expense
    confidence: float = 0.0


SYSTEM_EXTRACTOR = """You are an accounts-payable assistant for a small company based in Andorra.
You receive supplier documents (usually PDF invoices, sometimes receipts or non-invoice documents).

Rules:
- If the document is NOT an invoice/receipt (ads, terms, delivery notes, payment reminders), set \
is_invoice=false.
- Extract amounts exactly as printed; never invent values. Leave fields null when not present.
- Dates in ISO format (yyyy-mm-dd). Currency as ISO 4217 code.
- tax_rate is the main tax percentage applied (IGI/VAT). If multiple rates, use the dominant one and rely \
on lines for detail.
- suggested_category must be chosen from the provided category list, or null if none fits.
- human_summary: one short sentence in Spanish describing the purchase (e.g. "Suscripción mensual de Notion").
- confidence: your own 0-1 estimate of extraction accuracy (consider scan quality, ambiguity, missing fields).
"""

# Rough €/token pricing for cost estimates in the jobs ledger (July 2026)
_PRICE_PER_MTOK = {
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),
}


def _estimate_cost(model: str, tokens_in: int, tokens_out: int) -> float:
    price_in, price_out = _PRICE_PER_MTOK.get(model, (5.0, 25.0))
    return tokens_in / 1_000_000 * price_in + tokens_out / 1_000_000 * price_out


def _get_client() -> anthropic.AsyncAnthropic:
    api_key = get_infra().anthropic_api_key
    if not api_key:
        raise InvalidStateError("Anthropic API key not configured")
    return anthropic.AsyncAnthropic(api_key=api_key)


async def _extract_without_grammar(client, request: dict):
    """Fallback when the structured-output grammar keeps timing out: ask for
    plain JSON and validate it through the same Pydantic model."""
    import json as _json

    plain = dict(request)
    plain.pop("output_format", None)
    schema = InvoiceExtraction.model_json_schema()
    plain["system"] = (
        request["system"]
        + "\n\nReturn ONLY a JSON object (no prose, no code fences) matching this JSON Schema:\n"
        + _json.dumps(schema)
    )
    response = await client.messages.create(**plain)
    text = next(block.text for block in response.content if block.type == "text")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise InvalidStateError("AI fallback returned no JSON object")
    extraction = InvoiceExtraction.model_validate(_json.loads(text[start : end + 1]))
    return response, extraction


async def extract_invoice(
    db: AsyncSession,
    pdf_bytes: bytes,
    categories: list[str],
    input_ref: str,
) -> tuple[InvoiceExtraction, AIJob]:
    """Run extraction and record the AI job (tokens + estimated cost)."""
    settings: AISettings = await get_setting(db, "ai")
    job = AIJob(kind=AIJobKind.extract_invoice, input_ref=input_ref,
                model=settings.model, status=AIJobStatus.running)
    db.add(job)
    await db.flush()

    try:
        client = _get_client()
        request = dict(
            model=settings.model,
            max_tokens=16000,
            system=SYSTEM_EXTRACTOR
            + ("\n" + settings.extra_instructions if settings.extra_instructions else ""),
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.standard_b64encode(pdf_bytes).decode(),
                        },
                    },
                    {
                        "type": "text",
                        "text": (
                            "Extract this supplier document. Available categories: "
                            + ", ".join(categories)
                        ),
                    },
                ],
            }],
            output_format=InvoiceExtraction,
        )
        # First use of a structured-output schema compiles it server-side and
        # can 400 with "Grammar compilation timed out". Retry once; if the
        # schema keeps timing out, fall back to plain JSON prompting — same
        # model, response validated through the same Pydantic model.
        import asyncio

        import anthropic as _anthropic

        extraction: InvoiceExtraction | None = None
        response = None
        for attempt in range(2):
            try:
                response = await client.messages.parse(**request)
                extraction = response.parsed_output
                break
            except _anthropic.BadRequestError as exc:
                message = str(exc).lower()
                if "schema is too complex" in message:
                    break  # deterministic rejection: go straight to the fallback
                if "grammar compilation" in message:
                    if attempt == 0:
                        await asyncio.sleep(15)
                    continue  # transient: retry once, then fall back
                raise
        if extraction is None:
            response, extraction = await _extract_without_grammar(client, request)
        job.status = AIJobStatus.done
        job.tokens_in = response.usage.input_tokens
        job.tokens_out = response.usage.output_tokens
        job.cost_estimate = Decimal(
            str(round(_estimate_cost(settings.model, job.tokens_in, job.tokens_out), 6))
        )
        job.result = extraction.model_dump()
        job.finished_at = utcnow()
        return extraction, job
    except Exception as exc:
        job.status = AIJobStatus.failed
        job.error = str(exc)
        job.finished_at = utcnow()
        raise


async def monthly_spend_eur(db: AsyncSession) -> float:
    """Total estimated AI spend for the current calendar month."""
    from sqlalchemy import func, select

    now = utcnow()
    stmt = select(func.coalesce(func.sum(AIJob.cost_estimate), 0)).where(
        AIJob.created_at >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    )
    return float((await db.execute(stmt)).scalar())


async def check_budget(db: AsyncSession) -> None:
    """Raise if the configured monthly budget is exhausted."""
    settings: AISettings = await get_setting(db, "ai")
    spent = await monthly_spend_eur(db)
    if spent >= settings.monthly_budget_eur:
        raise InvalidStateError(
            f"AI monthly budget exhausted ({spent:.2f}€ / {settings.monthly_budget_eur:.2f}€)"
        )
