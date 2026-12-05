"""AI reconciliation suggestions for the residual.

A second, opt-in, asynchronous pass over the movements the deterministic engine
and the ledger rails could not place. Two modes, chosen per movement:

- DISAMBIGUATION — when open documents of the same amount exist but the engine
  couldn't tell which (recurring identical charges: Google 27.60/mo, whose bank
  descriptor doesn't resemble the contact). The model picks WHICH document to
  link; accepting goes through the normal invoice/expense path.
- POSTING — when there is no matching document: propose a write-off (bank fee /
  FX) a human can accept, or an advisory note (shareholder draw, tax, expense).

It NEVER applies anything. Every batch is logged as an AIJob and gated by the
monthly budget; the worker runs inside tenant_context.
"""

import json
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_service import AISettings, get_setting
from app.db.base import utcnow
from app.db.models.ai import AIJob, AIJobKind, AIJobStatus
from app.db.models.banking import BankTransaction, TxStatus
from app.modules.ai.extractor import _estimate_cost, _get_client, check_budget

# ----- posting vocabulary (Class B) -----
SuggestionKind = Literal[
    "writeoff.bank_fee",
    "writeoff.fx_difference",
    "writeoff.discount",
    "writeoff.rounding",
    "advisory.transfer",
    "advisory.tax_or_public_body",
    "advisory.shareholder_draw",
    "advisory.expense",
    "none",
]

_WRITEOFF_KIND = {
    "writeoff.bank_fee": "bank_fee",
    "writeoff.fx_difference": "fx_difference",
    "writeoff.discount": "discount",
    "writeoff.rounding": "rounding",
}

POSTING_BATCH = 15
DISAMB_BATCH = 8            # smaller: each movement carries its candidate list
DISAMB_MAX_CANDIDATES = 8  # closest-dated candidates offered per movement
_MAX_TOKENS = 4000


class PostingSuggestion(BaseModel):
    tx_id: str = Field(description="Echo the movement id exactly as given.")
    kind: SuggestionKind
    confidence: int = Field(description="0-100: how sure you are a human would accept this.")
    reason: str = Field(description="One short line (English) on which tokens drove the choice.")
    human_summary: str = Field(description="ONE short sentence in Spanish for the operator.")


class PostingBatch(BaseModel):
    suggestions: list[PostingSuggestion]


class DisambiguationPick(BaseModel):
    tx_id: str = Field(description="Echo the movement id exactly.")
    chosen_candidate_id: str | None = Field(
        description="The id of the ONE candidate this movement most likely pays — MUST be one "
        "of the candidate ids given for this movement, or null if none is a good fit."
    )
    confidence: int = Field(description="0-100, driven mostly by date proximity / recurrence.")
    human_summary: str = Field(description="ONE short sentence in Spanish naming the document.")


class DisambiguationBatch(BaseModel):
    picks: list[DisambiguationPick]


SYSTEM_POSTING = """You classify no-document bank movements for a small company based in Andorra.
These movements have no matching invoice, expense, payroll or tax liability — decide what each one is.

Accounting context: Andorran PGC double-entry, IGI (not Spanish IVA), CASS. NO AEAT/Verifactu. Never \
suggest Spanish-tax treatment.

For each movement choose exactly one `kind`:
- writeoff.bank_fee — pure bank/card/account service charges, "DESP.D'ADMCIO", Wise service charges ("Wise \
Charges for:") with no principal.
- writeoff.fx_difference — a standalone explicit FX fee line ONLY. NEVER a currency conversion ("Se han \
convertido 400 USD a 344.51 EUR") — classify a conversion as advisory.transfer.
- writeoff.discount / writeoff.rounding — tiny residual amounts only.
- advisory.transfer — internal transfer or a currency conversion between own balances.
- advisory.tax_or_public_body — a payment to GOVERN/CASS/M.I.GOVERN or a tax refund.
- advisory.shareholder_draw — money to a NAMED natural person that is not payroll.
- advisory.expense — an operating cost that should be registered as a proper expense document.
- none — you cannot tell.

Rules: never invent amounts. Owner draws to a named person are NOT expenses. human_summary in one short \
Spanish sentence. Prefer `none` over a guess."""

SYSTEM_DISAMBIGUATION = """You reconcile bank movements for a small Andorran company. Each movement below \
already has a short list of CANDIDATE documents of the same amount (open invoices or expenses). Your job \
is to pick WHICH ONE the movement most likely settles — this is usually a recurring charge (e.g. a monthly \
SaaS subscription) where the bank descriptor and the supplier's legal name differ ("GOOGLE GSUITE_R" on \
the statement vs "GOOGLE CLOUD EMEA LIMITED" on the invoice).

Pick by: (1) same supplier — match the bank descriptor to the candidate's contact even when the wording \
differs ("SUPPORTPAL* ... ISLEWORTH" ↔ "SUPPORTPAL LIMITED"); (2) date proximity — a payment usually \
settles the closest open document of that supplier, oldest-first when several are equally plausible.

The movement amount may DIFFER from the document amount — a card charge is often billed in USD and \
converted to EUR (with a small fee), so a 24.95 USD charge may appear as 24.21 EUR while the invoice is in \
another amount. Match by supplier and date; when the amount only roughly lines up, still pick the most \
likely document but LOWER the confidence and say so in human_summary.

Return, for each tx_id, the `chosen_candidate_id` from THAT movement's candidate list (never an id from \
another movement, never an invented id), or null if no candidate is even the same supplier. \
`human_summary`: one short Spanish sentence naming the chosen document. Set a low confidence when \
uncertain."""


async def _call_posting(system: str, movements: list[dict], model: str):
    """One posting batch through Claude. Isolated so tests can monkeypatch it."""
    client = _get_client()
    response = await client.messages.parse(
        model=model,
        max_tokens=_MAX_TOKENS,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{
            "role": "user",
            "content": "Classify these movements. One suggestion per tx_id:\n"
            + json.dumps(movements, ensure_ascii=False),
        }],
        output_format=PostingBatch,
    )
    return response.parsed_output, response.usage.input_tokens, response.usage.output_tokens


async def _call_disambiguation(system: str, movements: list[dict], model: str):
    """One disambiguation batch through Claude. Isolated for tests."""
    client = _get_client()
    response = await client.messages.parse(
        model=model,
        max_tokens=_MAX_TOKENS,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{
            "role": "user",
            "content": "Pick the document each movement settles. One pick per tx_id:\n"
            + json.dumps(movements, ensure_ascii=False),
        }],
        output_format=DisambiguationBatch,
    )
    return response.parsed_output, response.usage.input_tokens, response.usage.output_tokens


def _movement_payload(tx: BankTransaction) -> dict:
    return {
        "tx_id": str(tx.id),
        "date": tx.booking_date.isoformat(),
        "amount": f"{Decimal(tx.amount):.2f}",
        "counterparty": tx.counterparty_name or "",
        "description": tx.description or "",
    }


def _disamb_payload(tx: BankTransaction, candidates: list) -> dict:
    payload = _movement_payload(tx)
    payload["candidates"] = [
        {
            "id": str(c.target_id),
            "type": c.target_type,
            "document": c.document_number,
            "contact": c.contact_name,
            "date": c.doc_date.isoformat() if c.doc_date else None,
            "amount": f"{c.amount_open:.2f}",
        }
        for c in candidates
    ]
    return payload


def _has_ai_suggestion(tx: BankTransaction) -> bool:
    return any((s or {}).get("source") == "ai" for s in (tx.suggestions or []))


def _keep_non_ai(tx: BankTransaction) -> list[dict]:
    return [s for s in (tx.suggestions or []) if (s or {}).get("source") != "ai"]


def _skip_marker() -> dict:
    return {"source": "ai", "kind": "none", "skip": True}


def _serialize_posting(sug: PostingSuggestion) -> dict:
    writeoff_kind = _WRITEOFF_KIND.get(sug.kind)
    return {
        "source": "ai",
        "target_type": "writeoff" if writeoff_kind else "advisory",
        "writeoff_kind": writeoff_kind,
        "kind": sug.kind,
        "advisory": writeoff_kind is None,
        "score": float(sug.confidence),
        "level": 7,
        "explanation": sug.reason,
        "human_summary": sug.human_summary,
    }


def _serialize_disamb(candidate, pick: DisambiguationPick) -> dict:
    return {
        "source": "ai",
        "kind": "disambiguation",
        "target_type": candidate.target_type,       # invoice | expense → normal accept path
        "target_id": str(candidate.target_id),
        "document_number": candidate.document_number,
        "contact_name": candidate.contact_name,
        "amount_open": str(candidate.amount_open),
        "score": float(pick.confidence),
        "level": 7,
        "human_summary": pick.human_summary,
    }


def _vendor_in_movement(candidate, tx_tokens: set[str]) -> bool:
    """True when the candidate's supplier name shares a word of 4+ characters
    with the bank movement's counterparty/description tokens."""
    from app.modules.recon import engine

    key = engine.normalize_counterparty(candidate.contact_name)
    return bool(key) and any(len(t) >= 4 and t in tx_tokens for t in key.split())


async def run_ai_recon_suggest(db: AsyncSession, account_id=None) -> str:
    """Annotate the money-out residual with AI suggestions. Movements that have
    same-amount open documents go to disambiguation (pick which document);
    the rest to posting classification. Idempotent (skips annotated rows) and
    committed per batch; budget-gated."""
    from app.modules.recon import engine

    cfg: AISettings = await get_setting(db, "ai")

    stmt = select(BankTransaction).where(
        BankTransaction.deleted_at.is_(None),
        BankTransaction.status.in_((TxStatus.unmatched, TxStatus.suggested)),
        BankTransaction.amount < 0,
    ).order_by(BankTransaction.booking_date)
    if account_id is not None:
        stmt = stmt.where(BankTransaction.bank_account_id == account_id)
    rows = [tx for tx in (await db.execute(stmt)).scalars().all() if not _has_ai_suggestion(tx)]
    rows = rows[: cfg.recon_suggest_max_movements]

    disamb: list[tuple[BankTransaction, list]] = []
    posting: list[BankTransaction] = []
    for tx in rows:
        candidates = await engine.load_candidates(db, tx)
        tx_abs = abs(Decimal(tx.amount))
        tx_tokens = set(
            engine.normalize_counterparty(
                f"{tx.counterparty_name or ''} {tx.description or ''}"
            ).split()
        )

        # Route to disambiguation when a document plausibly belongs to this
        # movement: same EXACT amount (recurring identical charges whose bank name
        # differs from the contact), OR the candidate's supplier name appears in
        # the movement (a card charge to a vendor whose EUR amount differs from
        # the invoice, e.g. a USD conversion). A tiny bank fee matches neither, so
        # it stays in posting classification (write-off).
        same = [c for c in candidates if c.amount_open == tx_abs or _vendor_in_movement(c, tx_tokens)]
        if same:
            seen: set = set()
            uniq = [c for c in same if not (c.target_id in seen or seen.add(c.target_id))]
            uniq.sort(key=lambda c: abs((tx.booking_date - c.doc_date).days) if c.doc_date else 10**6)
            disamb.append((tx, uniq[:DISAMB_MAX_CANDIDATES]))
        else:
            posting.append(tx)

    annotated = await _run_disambiguation(db, cfg, disamb)
    annotated += await _run_posting(db, cfg, posting)
    return f"annotated={annotated}"


async def _record_job(db, cfg, ref, tokens_in, tokens_out) -> AIJob:
    job = AIJob(
        kind=AIJobKind.suggest_match, model=cfg.recon_suggest_model, input_ref=ref,
        status=AIJobStatus.done, tokens_in=tokens_in, tokens_out=tokens_out,
        cost_estimate=Decimal(str(round(_estimate_cost(cfg.recon_suggest_model, tokens_in, tokens_out), 6))),
        finished_at=utcnow(),
    )
    db.add(job)
    return job


async def _run_disambiguation(db, cfg, items: list[tuple]) -> int:
    annotated = 0
    for start in range(0, len(items), DISAMB_BATCH):
        batch = items[start : start + DISAMB_BATCH]
        await check_budget(db)
        try:
            result, ti, to = await _call_disambiguation(
                SYSTEM_DISAMBIGUATION,
                [_disamb_payload(tx, cands) for tx, cands in batch],
                cfg.recon_suggest_model,
            )
            picks = {p.tx_id: p for p in result.picks}
            for tx, cands in batch:
                by_id = {str(c.target_id): c for c in cands}
                pick = picks.get(str(tx.id))
                keep = _keep_non_ai(tx)
                if pick and pick.chosen_candidate_id in by_id:   # hallucination guard
                    tx.suggestions = keep + [_serialize_disamb(by_id[pick.chosen_candidate_id], pick)]
                    if tx.status == TxStatus.unmatched:
                        tx.status = TxStatus.suggested
                    annotated += 1
                else:
                    tx.suggestions = keep + [_skip_marker()]
            await _record_job(db, cfg, f"recon-disamb:{len(batch)}", ti, to)
        except Exception as exc:
            db.add(AIJob(kind=AIJobKind.suggest_match, model=cfg.recon_suggest_model,
                         input_ref=f"recon-disamb:{len(batch)}", status=AIJobStatus.failed,
                         error=str(exc)[:500], finished_at=utcnow()))
        await db.commit()
    return annotated


async def _run_posting(db, cfg, rows: list) -> int:
    annotated = 0
    for start in range(0, len(rows), POSTING_BATCH):
        batch = rows[start : start + POSTING_BATCH]
        await check_budget(db)
        try:
            result, ti, to = await _call_posting(
                SYSTEM_POSTING, [_movement_payload(tx) for tx in batch], cfg.recon_suggest_model
            )
            by_sug = {s.tx_id: s for s in result.suggestions}
            for tx in batch:
                sug = by_sug.get(str(tx.id))
                keep = _keep_non_ai(tx)
                if sug is not None and sug.kind != "none":
                    tx.suggestions = keep + [_serialize_posting(sug)]
                    if tx.status == TxStatus.unmatched:
                        tx.status = TxStatus.suggested
                    annotated += 1
                else:
                    tx.suggestions = keep + [_skip_marker()]
            await _record_job(db, cfg, f"recon-posting:{len(batch)}", ti, to)
        except Exception as exc:
            db.add(AIJob(kind=AIJobKind.suggest_match, model=cfg.recon_suggest_model,
                         input_ref=f"recon-posting:{len(batch)}", status=AIJobStatus.failed,
                         error=str(exc)[:500], finished_at=utcnow()))
        await db.commit()
    return annotated
