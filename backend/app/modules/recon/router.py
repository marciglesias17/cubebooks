import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.core.settings_service import ReconciliationSettings, get_setting
from app.db.models.banking import BankAccount, BankTransaction, TxStatus
from app.db.models.recon import (
    MatchedBy,
    Reconciliation,
    ReconciliationRule,
    ReconTargetType,
    WriteoffKind,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.recon import engine

router = APIRouter(prefix="/recon", tags=["reconciliation"])

accountant = require_role(UserRole.accountant)


@router.post("/run")
async def run_engine(
    account_id: uuid.UUID | None = None,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Run the matching cascade over unmatched/suggested transactions."""
    stmt = select(BankTransaction).where(
        BankTransaction.deleted_at.is_(None),
        BankTransaction.status.in_((TxStatus.unmatched, TxStatus.suggested)),
    )
    if account_id is not None:
        stmt = stmt.where(BankTransaction.bank_account_id == account_id)
    txs = (await db.execute(stmt)).scalars().all()
    for tx in txs:
        await engine.run_for_transaction(db, tx)
    # Second pass over what stayed suggested: auto-matches later in the first
    # pass may have settled documents that earlier suggestions still point at.
    for tx in txs:
        if tx.status == TxStatus.suggested:
            await engine.run_for_transaction(db, tx)
    auto = suggested = unmatched = 0
    for tx in txs:
        if tx.status == TxStatus.matched_auto:
            auto += 1
        elif tx.status == TxStatus.suggested:
            suggested += 1
        elif tx.status == TxStatus.unmatched:
            unmatched += 1
    await audit(db, user_id=user.id, entity="recon_run", entity_id=account_id, action="run",
                after={"auto": auto, "suggested": suggested, "unmatched": unmatched})
    await db.commit()
    return {"processed": len(txs), "auto": auto, "suggested": suggested, "unmatched": unmatched}


@router.post("/ai-suggest")
async def ai_suggest(
    account_id: uuid.UUID | None = None,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue the opt-in AI pass that proposes a posting (write-off / advisory)
    for the no-document residual. Budget-gated at enqueue; the worker re-checks
    per batch. Never applies anything — a human accepts the write-off suggestions."""
    from app.core.queue import get_arq
    from app.db.tenancy import require_current_org
    from app.modules.ai.extractor import check_budget

    cfg = await get_setting(db, "ai")
    if not cfg.recon_suggest_enabled:
        raise InvalidStateError("Las sugerencias de conciliación con IA están desactivadas")
    await check_budget(db)   # fast-fail if this month's budget is already spent
    queue = await get_arq()
    job = await queue.enqueue_job(
        "ai_recon_suggest", str(require_current_org()),
        str(account_id) if account_id else None,
    )
    return {"enqueued": True, "job_id": job.job_id if job else None}


class AiWriteoffAcceptIn(BaseModel):
    """Bulk-accept every AI write-off suggestion of ONE kind above a confidence
    threshold (optionally scoped to an account / capped by amount)."""
    writeoff_kind: WriteoffKind
    min_confidence: int = 85
    account_id: uuid.UUID | None = None
    max_amount: Decimal | None = None


def _ai_writeoff_suggestion(tx: BankTransaction, kind: WriteoffKind, min_conf: int) -> dict | None:
    """The tx's AI write-off suggestion of `kind` at/above `min_conf`, if any."""
    for s in tx.suggestions or []:
        if (
            (s or {}).get("source") == "ai"
            and s.get("target_type") == "writeoff"
            and s.get("writeoff_kind") == kind.value
            and float(s.get("score") or 0.0) >= min_conf
        ):
            return s
    return None


@router.post("/ai/accept-writeoffs")
async def ai_accept_writeoffs(
    body: AiWriteoffAcceptIn,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Accept, in one go, every money-out movement carrying an AI write-off
    suggestion of the requested kind and confidence. Each is re-verified and
    posted through the normal write-off path (matched_by=ai); advisory AI
    suggestions are never touched."""
    stmt = select(BankTransaction).where(
        BankTransaction.deleted_at.is_(None),
        BankTransaction.status.in_((TxStatus.unmatched, TxStatus.suggested)),
        BankTransaction.amount < 0,
    )
    if body.account_id is not None:
        stmt = stmt.where(BankTransaction.bank_account_id == body.account_id)
    txs = (await db.execute(stmt)).scalars().all()

    accepted = 0
    total = Decimal("0")
    for tx in txs:
        if _ai_writeoff_suggestion(tx, body.writeoff_kind, body.min_confidence) is None:
            continue
        amount = abs(Decimal(tx.amount))
        if body.max_amount is not None and amount > Decimal(body.max_amount):
            continue
        link = Reconciliation(
            bank_transaction_id=tx.id, target_type=ReconTargetType.writeoff,
            writeoff_kind=body.writeoff_kind, amount_applied=amount,
            matched_by=MatchedBy.ai, created_by=user.id, explanation="write-off IA (lote)",
        )
        db.add(link)
        tx.status = TxStatus.matched_manual
        tx.suggestions = None
        await _post_link(db, link, tx)
        accepted += 1
        total += amount
    await audit(db, user_id=user.id, entity="recon_run", entity_id=body.account_id,
                action="ai_accept_writeoffs",
                after={"kind": body.writeoff_kind.value, "min_confidence": body.min_confidence,
                       "accepted": accepted, "total": str(total)})
    await db.commit()
    return {"accepted": accepted, "total": str(total)}


@router.post("/accept-historical")
async def accept_historical(
    min_score: float = 98,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Bulk-accept unambiguous historical suggestions left by a migration.

    A suggested transaction qualifies when its TOP suggestion points at one
    single settled document ("histórico: ..."), scores at least min_score and
    matches the transaction amount to the cent. Each acceptance goes through
    the same path as a manual match, so settled documents post nothing to the
    journal (the payment was already booked in the source system)."""
    stmt = select(BankTransaction).where(
        BankTransaction.deleted_at.is_(None),
        BankTransaction.status == TxStatus.suggested,
    )
    txs = (await db.execute(stmt)).scalars().all()
    accepted = skipped = 0
    for tx in txs:
        top = (tx.suggestions or [{}])[0]
        tx_abs = abs(Decimal(tx.amount))
        if (
            top.get("target_type") not in ("invoice", "expense")
            or not str(top.get("explanation") or "").startswith(engine.SETTLED_PREFIX)
            or float(top.get("score") or 0.0) < min_score
            or Decimal(str(top.get("amount_open") or "0")) != tx_abs
        ):
            skipped += 1
            continue
        # Re-resolve against live documents: the suggestion may be stale
        candidates = await engine.load_candidates(db, tx)
        candidate = next(
            (c for c in candidates if str(c.target_id) == top.get("target_id") and c.settled),
            None,
        )
        if candidate is None or candidate.amount_open != tx_abs:
            skipped += 1
            continue
        match = engine.Match(
            candidate, int(top.get("level") or 0),
            float(top.get("score") or 0.0), str(top.get("explanation")),
        )
        await engine.apply_match(db, tx, match, MatchedBy.manual, user_id=user.id)
        await engine.learn_alias(db, tx.counterparty_name, candidate.contact_id)
        accepted += 1
    await audit(db, user_id=user.id, entity="recon_run", entity_id=None,
                action="accept_historical",
                after={"accepted": accepted, "skipped": skipped, "min_score": min_score})
    await db.commit()
    return {"accepted": accepted, "skipped": skipped}


class GroupTargetIn(BaseModel):
    target_type: Literal["invoice", "expense"]
    target_id: uuid.UUID
    amount_applied: Decimal


class ManualMatchIn(BaseModel):
    # "group" is API-only: it fans out into one invoice/expense link per target
    target_type: Literal["invoice", "expense", "transfer", "writeoff", "group", "ledger"]
    target_id: uuid.UUID | None = None          # invoice/expense id; counterpart tx for
                                                # transfer; settled sub-item (payslip) for ledger
    writeoff_kind: WriteoffKind | None = None   # required for writeoff
    writeoff_category_id: uuid.UUID | None = None
    account_code: str | None = None             # required for ledger (PGC account to settle)
    contact_id: uuid.UUID | None = None         # ledger 551: shareholder Contact
    draw_kind: Literal["loan", "remuneration"] | None = None  # required for ledger 551
    amount_applied: Decimal | None = None       # defaults to |tx.amount| capped by open amount
    targets: list[GroupTargetIn] | None = None  # required for group
    from_ai: bool = False                       # accepting an AI suggestion → stamp MatchedBy.ai


async def _post_link(db: AsyncSession, link: Reconciliation, tx: BankTransaction) -> None:
    """Flush the freshly created link and post it to the journal."""
    await db.flush()
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    bank_account = await db.get(BankAccount, tx.bank_account_id)
    await accounting.post_reconciliation(db, link, tx, bank_account)


@router.post("/transactions/{tx_id}/match")
async def manual_match(
    tx_id: uuid.UUID, body: ManualMatchIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    tx = await db.get(BankTransaction, tx_id)
    if tx is None or tx.deleted_at is not None:
        raise NotFoundError("Transaction not found")
    if tx.status in (TxStatus.matched_auto, TxStatus.matched_manual):
        raise InvalidStateError("Transaction is already matched; unmatch first")

    if body.target_type == "writeoff":
        if body.writeoff_kind is None:
            raise InvalidStateError("writeoff_kind is required")
        link = Reconciliation(
            bank_transaction_id=tx.id, target_type=ReconTargetType.writeoff,
            writeoff_kind=body.writeoff_kind, writeoff_category_id=body.writeoff_category_id,
            amount_applied=body.amount_applied or abs(Decimal(tx.amount)),
            matched_by=MatchedBy.ai if body.from_ai else MatchedBy.manual,
            created_by=user.id, explanation="write-off IA" if body.from_ai else "manual write-off",
        )
        db.add(link)
        tx.status = TxStatus.matched_manual
        tx.suggestions = None
        await _post_link(db, link, tx)
    elif body.target_type == "transfer":
        if body.target_id is not None:
            # Paired transfer (e.g. accepting an engine suggestion): settle both legs
            other = await db.get(BankTransaction, body.target_id)
            if other is None or other.deleted_at is not None:
                raise NotFoundError("Counterpart transaction not found")
            if other.id == tx.id or other.status in (
                TxStatus.matched_auto, TxStatus.matched_manual, TxStatus.excluded
            ):
                raise InvalidStateError("Counterpart transaction is not open for matching")
            await engine.apply_transfer(db, tx, other, MatchedBy.manual, user_id=user.id)
        else:
            # Single-sided transfer mark (counterpart not imported yet)
            link = Reconciliation(
                bank_transaction_id=tx.id, target_type=ReconTargetType.transfer,
                amount_applied=abs(Decimal(tx.amount)), matched_by=MatchedBy.manual,
                created_by=user.id, explanation="transfer between own accounts",
            )
            db.add(link)
            tx.status = TxStatus.matched_manual
            tx.suggestions = None
            await _post_link(db, link, tx)
    elif body.target_type == "group":
        if not body.targets or len(body.targets) < 2:
            raise InvalidStateError("targets (at least 2) are required for a group match")
        candidates = await engine.load_candidates(db, tx)
        by_id = {c.target_id: c for c in candidates}
        combo, amounts = [], []
        for target in body.targets:
            candidate = by_id.get(target.target_id)
            if candidate is None or candidate.target_type != target.target_type:
                raise NotFoundError(
                    "Un documento del grupo ya no está abierto — vuelve a ejecutar "
                    "el motor para refrescar sugerencias"
                )
            applied = Decimal(target.amount_applied)
            if applied <= 0 or applied > candidate.amount_open:
                raise InvalidStateError("amount_applied exceeds the document's open amount")
            combo.append(candidate)
            amounts.append(applied)
        cfg: ReconciliationSettings = await get_setting(db, "reconciliation")
        tx_abs = abs(Decimal(tx.amount))
        tolerance = max(
            Decimal(str(cfg.amount_tolerance_abs)),
            tx_abs * Decimal(str(cfg.amount_tolerance_pct)) / Decimal("100"),
        )
        if abs(sum(amounts, Decimal("0")) - tx_abs) > tolerance:
            raise InvalidStateError("group total does not match the transaction amount")
        await engine.apply_group_match(
            db, tx, combo, MatchedBy.manual, user_id=user.id, amounts=amounts
        )
        contact_ids = {c.contact_id for c in combo}
        if len(contact_ids) == 1:  # alias only when the whole group shares one contact
            await engine.learn_alias(db, tx.counterparty_name, contact_ids.pop())
    elif body.target_type == "ledger":
        # Settle a bank movement against a PGC account (no document): payroll net
        # (46500000, by payslip) or a tax liability (IRPF 47510 / CASS 47600, by
        # live balance). The accept path is the sole posting authority, so every
        # guard lives here — the engine's detection is advisory. Balances are
        # recomputed under a row lock (a duplicate import may have settled the
        # target between suggestion and accept — TOCTOU).
        from app.db.models.accounting import AccountKind, ChartAccount
        from app.db.models.payroll import Payslip

        if not body.account_code:
            raise InvalidStateError("account_code es obligatorio para una conciliación contable")
        account = (
            await db.execute(
                select(ChartAccount).where(ChartAccount.code == body.account_code).with_for_update()
            )
        ).scalar_one_or_none()
        if account is None or not account.is_active:
            raise NotFoundError(f"Cuenta contable desconocida o inactiva: {body.account_code}")
        allowed = (
            (engine.NET_PAYABLE_ACCOUNT, engine.SHAREHOLDER_ACCOUNT)
            + engine.TAX_LIABILITY_ACCOUNTS
        )
        if account.code not in allowed:
            raise InvalidStateError(
                f"La cuenta {account.code} aún no está habilitada para conciliación directa"
            )
        # A P&L account would double-count: payroll already booked D 640 at confirm.
        if account.kind in (AccountKind.income, AccountKind.expense):
            raise InvalidStateError(
                "Una conciliación contable sólo salda cuentas de balance, no de gasto/ingreso"
            )
        bank_account = await db.get(BankAccount, tx.bank_account_id)
        if account.code == bank_account.ledger_account_code:
            raise InvalidStateError("No se puede conciliar una cuenta contra su propia cuenta de banco")

        tx_abs = abs(Decimal(tx.amount))
        cfg: ReconciliationSettings = await get_setting(db, "reconciliation")
        tolerance = Decimal(str(cfg.amount_tolerance_abs))

        slip = None
        link_contact_id: uuid.UUID | None = None
        if account.code == engine.SHAREHOLDER_ACCOUNT:
            # A draw CREATES a receivable — no pre-existing balance to cap. Loan
            # only: remuneration belongs in payroll (IRPF/CASS), not the 551 c/c.
            from app.db.models.contacts import Contact

            if body.draw_kind is None:
                raise InvalidStateError("Indica el tipo de retirada (préstamo / remuneración)")
            if body.draw_kind == "remuneration":
                raise InvalidStateError("Una remuneración se registra vía nómina, no contra 551")
            if body.contact_id is None:
                raise InvalidStateError("Falta el socio (contact_id)")
            contact = await db.get(Contact, body.contact_id)
            if contact is None:
                raise NotFoundError("Socio no encontrado")
            link_contact_id = contact.id
            amount_applied = (
                Decimal(body.amount_applied) if body.amount_applied is not None else tx_abs
            )
            if amount_applied <= 0 or (tx_abs - amount_applied).copy_abs() > tolerance:
                raise InvalidStateError("amount_applied fuera de rango")
        else:
            # payroll / tax: bound by the target's live balance (payslip net for
            # payroll, else the account's outstanding liability).
            if account.code == engine.NET_PAYABLE_ACCOUNT:
                if body.target_id is None:
                    raise InvalidStateError("Falta la nómina (target_id) a saldar")
                slip = (
                    await db.execute(
                        select(Payslip).where(Payslip.id == body.target_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if slip is None:
                    raise NotFoundError("Nómina no encontrada")
                open_balance = Decimal(slip.net) - await engine.paid_amount(
                    db, ReconTargetType.ledger, slip.id
                )
            else:
                open_balance = await engine.ledger_open_balance(db, account.code)
            if open_balance <= 0:
                raise InvalidStateError(
                    f"La cuenta {account.code} no tiene saldo pendiente que saldar"
                )
            # The movement clears (part of) the liability; the gap between the bank
            # amount and what is settled must be rounding-only, never a large residue.
            if body.amount_applied is not None:
                amount_applied = Decimal(body.amount_applied)
                if amount_applied <= 0 or amount_applied > open_balance:
                    raise InvalidStateError(f"Importe fuera de rango (pendiente {open_balance})")
            else:
                amount_applied = min(tx_abs, open_balance)
            if (tx_abs - amount_applied).copy_abs() > tolerance:
                raise InvalidStateError(
                    f"El movimiento ({tx_abs}) no cuadra con el saldo pendiente de "
                    f"{account.code} ({open_balance}); no puede saldarse contra esta cuenta"
                )
        link = Reconciliation(
            bank_transaction_id=tx.id, target_type=ReconTargetType.ledger,
            account_code=account.code, target_id=slip.id if slip else None,
            contact_id=link_contact_id, amount_applied=amount_applied,
            matched_by=MatchedBy.manual, created_by=user.id,
            explanation=f"Conciliación contra {account.code} {account.name}"[:255],
        )
        db.add(link)
        tx.status = TxStatus.matched_manual
        tx.suggestions = None
        await _post_link(db, link, tx)
        await engine.close_payroll_run_if_settled(db, link)
    else:
        if body.target_id is None:
            raise InvalidStateError("target_id is required")
        candidates = await engine.load_candidates(db, tx)
        candidate = next((c for c in candidates if c.target_id == body.target_id), None)
        if candidate is None:
            raise NotFoundError(
                "El documento sugerido ya no está abierto (probablemente se pagó con "
                "otro movimiento) — vuelve a ejecutar el motor para refrescar sugerencias"
            )
        match = engine.Match(candidate, 0, 100.0, "conciliación manual")
        if body.amount_applied is not None:
            candidate.amount_open = min(candidate.amount_open, Decimal(body.amount_applied))
        matched_by = MatchedBy.ai if body.from_ai else MatchedBy.manual
        await engine.apply_match(db, tx, match, matched_by, user_id=user.id)
        # Learning the alias from an accepted AI disambiguation is valuable: the
        # next identical charge then matches deterministically.
        await engine.learn_alias(db, tx.counterparty_name, candidate.contact_id)

    await audit(db, user_id=user.id, entity="bank_transaction", entity_id=tx.id, action="match",
                after={"target_type": body.target_type})
    await db.commit()
    return {"ok": True, "status": tx.status.value}


@router.post("/transactions/{tx_id}/unmatch")
async def unmatch(
    tx_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Remove reconciliation links and refresh document payment statuses."""
    tx = await db.get(BankTransaction, tx_id)
    if tx is None:
        raise NotFoundError("Transaction not found")
    links = (
        await db.execute(select(Reconciliation).where(Reconciliation.bank_transaction_id == tx.id))
    ).scalars().all()
    # Lazy import to avoid module cycles
    from app.db.models.accounting import JournalSource
    from app.modules.accounting import service as accounting

    affected: list[tuple[ReconTargetType, uuid.UUID]] = []
    ledger_payslips: list[uuid.UUID] = []
    for link in links:
        if link.target_id is not None and link.target_type in (
            ReconTargetType.invoice, ReconTargetType.expense
        ):
            affected.append((link.target_type, link.target_id))
        if (
            link.target_type == ReconTargetType.ledger
            and link.account_code == engine.NET_PAYABLE_ACCOUNT
            and link.target_id is not None
        ):
            ledger_payslips.append(link.target_id)
        if link.target_type == ReconTargetType.transfer and link.target_id is not None:
            # Paired transfer: release the counterpart leg as well
            back_links = (await db.execute(
                select(Reconciliation).where(
                    Reconciliation.bank_transaction_id == link.target_id,
                    Reconciliation.target_type == ReconTargetType.transfer,
                    Reconciliation.target_id == tx.id,
                )
            )).scalars().all()
            for back in back_links:
                await accounting.reverse_entries_for_source(
                    db, JournalSource.reconciliation, back.id
                )
                await db.delete(back)
            other = await db.get(BankTransaction, link.target_id)
            if other is not None and back_links:
                other.status = TxStatus.unmatched
                other.suggestions = None
        # Reverse the journal postings before the link disappears
        await accounting.reverse_entries_for_source(db, JournalSource.reconciliation, link.id)
        await db.delete(link)
    await db.flush()
    for target_type, target_id in affected:
        await engine._refresh_target_status(db, target_type, target_id)
        # Reopen fully-unpaid documents back to their natural state
        if target_type == ReconTargetType.invoice:
            from app.db.models.invoicing import Invoice, InvoiceStatus

            invoice = await db.get(Invoice, target_id)
            paid = await engine.paid_amount(db, target_type, target_id)
            if invoice and paid == 0 and invoice.status in (
                InvoiceStatus.paid, InvoiceStatus.partially_paid
            ):
                invoice.status = InvoiceStatus.sent if invoice.sent_at else InvoiceStatus.issued
        else:
            from app.db.models.expenses import Expense, ExpenseStatus

            expense = await db.get(Expense, target_id)
            paid = await engine.paid_amount(db, target_type, target_id)
            if expense and paid < Decimal(expense.total):
                expense.status = ExpenseStatus.pending
    for payslip_id in ledger_payslips:
        # Reopen a rail-settled payroll run to confirmed if a payslip is open again
        # (runs by the deleted-and-flushed link above). Legacy paid runs untouched.
        await engine.reopen_payroll_run_after_unmatch(db, payslip_id)
    tx.status = TxStatus.unmatched
    tx.suggestions = None
    await audit(db, user_id=user.id, entity="bank_transaction", entity_id=tx.id, action="unmatch")
    await db.commit()
    return {"ok": True}


@router.get("/transactions/{tx_id}/links")
async def list_links(
    tx_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    links = (
        await db.execute(select(Reconciliation).where(Reconciliation.bank_transaction_id == tx_id))
    ).scalars().all()
    return [
        {
            "id": str(link.id),
            "target_type": link.target_type.value,
            "target_id": str(link.target_id) if link.target_id else None,
            "writeoff_kind": link.writeoff_kind.value if link.writeoff_kind else None,
            "account_code": link.account_code,
            "amount_applied": str(link.amount_applied),
            "matched_by": link.matched_by.value,
            "score": link.score,
            "explanation": link.explanation,
        }
        for link in links
    ]


MAX_CANDIDATES = 50


@router.get("/transactions/{tx_id}/candidates")
async def list_candidates(
    tx_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Manual-match options for one movement: every open document on the right
    side (credit→invoices, debit→expenses), ranked like the engine ranks its
    suggestions — exact amount first, then known counterparty name, then date
    proximity — and capped so migrated backlogs stay browsable."""
    tx = await db.get(BankTransaction, tx_id)
    if tx is None or tx.deleted_at is not None:
        raise NotFoundError("Transaction not found")
    candidates = await engine.load_candidates(db, tx)

    tx_abs = abs(Decimal(tx.amount))
    tx_key = engine.normalize_counterparty(tx.counterparty_name or tx.description)

    def _rank(candidate: engine.Candidate) -> tuple:
        exact = candidate.amount_open == tx_abs
        name_hit = engine._names_similar(tx_key, candidate.contact_name)
        days = (
            abs((tx.booking_date - candidate.doc_date).days)
            if candidate.doc_date else 9999
        )
        return (not exact, not name_hit, days)

    candidates.sort(key=_rank)
    return [
        {
            "target_type": c.target_type,
            "target_id": str(c.target_id),
            "document_number": c.document_number,
            "contact_name": c.contact_name,
            "amount_open": str(c.amount_open),
            "doc_date": c.doc_date.isoformat() if c.doc_date else None,
            "settled": c.settled,
        }
        for c in candidates[:MAX_CANDIDATES]
    ]


# ---- Rules CRUD ----


class RuleIn(BaseModel):
    name: str
    priority: int = 100
    conditions: dict
    actions: dict
    is_active: bool = True

    @field_validator("conditions")
    @classmethod
    def _validate_regex(cls, v):
        # A user-supplied description_regex is matched against every transaction;
        # cap its length and ensure it compiles to limit ReDoS / invalid-regex 500s.
        rx = v.get("description_regex") if isinstance(v, dict) else None
        if rx is not None:
            if not isinstance(rx, str) or len(rx) > 200:
                raise ValueError("description_regex too long (max 200 chars)")
            import re as _re

            try:
                _re.compile(rx)
            except _re.error as exc:
                raise ValueError(f"Invalid description_regex: {exc}") from exc
        return v


class RuleOut(RuleIn):
    id: uuid.UUID
    model_config = {"from_attributes": True}


@router.get("/rules", response_model=list[RuleOut])
async def list_rules(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return (
        await db.execute(select(ReconciliationRule).order_by(ReconciliationRule.priority))
    ).scalars().all()


@router.post("/rules", response_model=RuleOut, status_code=201)
async def create_rule(
    body: RuleIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    row = ReconciliationRule(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="recon_rule", entity_id=row.id, action="create",
                after={"name": row.name})
    await db.commit()
    return row


@router.put("/rules/{rule_id}", response_model=RuleOut)
async def update_rule(
    rule_id: uuid.UUID, body: RuleIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    row = await db.get(ReconciliationRule, rule_id)
    if row is None:
        raise NotFoundError("Rule not found")
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await db.commit()
    return row
