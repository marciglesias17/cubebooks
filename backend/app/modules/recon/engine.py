"""Reconciliation engine — deterministic cascade with scoring.

Order per transaction:
  0. User rules (conditions → actions), by priority.
  T. Internal transfer detection (setting detect_transfers): an opposite-amount
     movement on another own account within 3 days pairs both legs → auto when
     the pairing is unambiguous in both directions, suggestions otherwise.
  1. Structured reference contains an open document number      → auto.
  2. Exact amount + known counterparty (alias/IBAN/name) + date window
                                                                 → auto if unique.
  3. Exact amount + date window                                  → auto if unique, else suggest.
  4. Fuzzy score (rapidfuzz token_set_ratio on names/numbers,
     date-distance penalty, amount tolerance)                    → auto only above the
     configured threshold AND with clear margin over the runner-up; else suggest.
  G. Grouped matching (setting group_matching): when no single document matched,
     look for 2..4 open documents of the resolved counterparty whose amounts sum
     to the transaction → auto only on exact sum with a unique combination.

Credits (amount > 0) match open sales invoices; debits match pending expenses.
With the match_settled setting enabled, already-paid documents that carry no
reconciliation links (migrated backlogs) are offered as "histórico" suggestions
that never post to the journal when accepted. They stay suggestion-only unless
auto_match_settled is also enabled, which lets them AUTO-match in the
unambiguous cases only: a unique level-1 reference hit, a single level-2
candidate, a monthly-series date tiebreak winner (levels 2/3), or a single
level-3 candidate with the exact amount.

Counterparty names are compared through normalize_counterparty(), which strips
accents, punctuation and legal-form suffixes, and learned aliases (ReconAlias,
upserted on every manual match) are consulted before name similarity.
All thresholds/tolerances come from panel settings (ReconciliationSettings).
"""

import calendar
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_service import ReconciliationSettings, get_setting
from app.db.models.banking import BankAccount, BankTransaction, TxStatus
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense, ExpenseStatus
from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
from app.db.models.payroll import Employee, PayrollRun, PayrollRunStatus, Payslip
from app.db.models.recon import (
    MatchedBy,
    ReconAlias,
    Reconciliation,
    ReconciliationRule,
    ReconTargetType,
)

OPEN_INVOICE_STATUSES = (
    InvoiceStatus.issued, InvoiceStatus.sent,
    InvoiceStatus.partially_paid, InvoiceStatus.overdue,
)

TRANSFER_DATE_WINDOW_DAYS = 3
TRANSFER_EXPLANATION = "transferencia entre cuentas propias"
SETTLED_PREFIX = "histórico: "
GROUP_MAX_SIZE = 4
GROUP_MAX_DOCS = 12          # subset-sum guard: newest N docs per counterparty
GROUP_MAX_SUGGESTIONS = 3
MAX_SINGLE_SUGGESTIONS = 3

# Ledger-liability detection (no-document movements settled against a PGC account)
NET_PAYABLE_ACCOUNT = "46500000"     # Remuneraciones pendientes de pago (payroll net)
# Tax liabilities a payment to a public body settles. IGI net-payable (a 47750
# liquidation account) is deliberately out of scope until a periodic IGI
# liquidation exists — 47700/47200 are cleared by that liquidation, not the bank.
TAX_LIABILITY_ACCOUNTS = ("47510000", "47600000")   # IRPF acreedor, CASS acreedora
# Substrings matched against the uppercased counterparty + description. Andorran
# statements mix Catalan and Spanish (and occasionally English), so each concept
# carries all three. Accent-free prefixes match regardless of accents.
_TAX_KEYWORDS = {
    "47510000": (            # income tax / public treasury / government
        "GOVERN", "GOBIERNO", "GOVERNMENT",          # ca / es / en
        "HISENDA", "HACIENDA", "TREASURY", "REVENUE",
        "TRIBUT", "TAX",                             # tributs/tributos · tax
        "IRPF", "IMPOST", "IMPUEST",                 # impost(os) · impuesto(s)
        "RETENC",                                    # retenció / retención
    ),
    "47600000": (            # social security (Andorra's CASS)
        "CASS", "SEGURETAT", "SEGURIDAD", "SOCIAL SECURITY",
    ),
}
_TAX_LABELS = {"47510000": "GOVERN d'Andorra — IRPF", "47600000": "CASS"}
SHAREHOLDER_ACCOUNT = "55100000"     # Socios y administradores, c/c (a draw = D 551 / C bank)
LEDGER_DATE_WINDOW_DAYS = 40         # payment lands within ~a month of the run's month-end
LEDGER_SUGGESTION_LEVEL = 6          # after documents (1-4) and groups (5) in the UI

# Legal-form suffixes dropped from counterparty names (post punctuation removal,
# so "S.L.U." has already collapsed into "SLU" by the time tokens are compared).
LEGAL_SUFFIX_TOKENS = frozenset({
    "SL", "SLU", "SA", "SAU", "GMBH", "LLC", "LTD", "LIMITED", "INC", "BV", "OU", "SARL",
})


@dataclass
class Candidate:
    target_type: str            # invoice | expense | ledger
    target_id: uuid.UUID | None
    document_number: str | None
    contact_id: uuid.UUID | None
    contact_name: str
    contact_iban: str | None
    amount_open: Decimal
    doc_date: date | None
    settled: bool = field(default=False)  # already paid at migration time (no links)
    account_code: str | None = field(default=None)   # ledger target: PGC account settled
    ledger_kind: str | None = field(default=None)     # "payroll" (taxes/551 in later phases)


@dataclass
class Match:
    candidate: Candidate
    level: int
    score: float
    explanation: str


def _norm(text: str | None) -> str:
    return " ".join((text or "").upper().split())


def normalize_counterparty(text: str | None) -> str:
    """Canonical key for counterparty names: uppercase, accent-stripped,
    punctuation-free, single-spaced and without legal-form suffixes, so bank
    descriptors like "COLDHOSTING S.L." line up with a contact "ColdHosting SL"."""
    upper = (text or "").upper()
    no_accents = "".join(
        ch for ch in unicodedata.normalize("NFKD", upper) if not unicodedata.combining(ch)
    )
    # Drop punctuation without inserting spaces so "S.L." collapses into "SL"
    cleaned = "".join(ch for ch in no_accents if ch.isalnum() or ch.isspace())
    tokens = [token for token in cleaned.split() if token not in LEGAL_SUFFIX_TOKENS]
    return " ".join(tokens)


def _names_similar(tx_key: str, contact_name: str | None) -> bool:
    candidate_key = normalize_counterparty(contact_name)
    if not tx_key or not candidate_key:
        return False
    if tx_key == candidate_key or fuzz.token_set_ratio(tx_key, candidate_key) >= 90:
        return True
    # Banks truncate counterparty names mid-word ("WASABI TECHNOLO"): treat
    # every token as matching when it is a >=4-char prefix of its counterpart.
    tx_tokens, cand_tokens = tx_key.split(), candidate_key.split()
    if not tx_tokens:
        return False
    shorter, longer = sorted((tx_tokens, cand_tokens), key=len)
    return all(
        any(
            (len(a) >= 4 and b.startswith(a)) or (len(b) >= 4 and a.startswith(b))
            for b in longer
        )
        for a in shorter
    )



def _date_tiebreak(
    matches: list[Match], tx: BankTransaction, allow_settled: bool = False
) -> Match | None:
    """Recurring-series resolver: several same-amount candidates (monthly
    subscriptions) are ambiguous as a set, but when one is clearly closest in
    date (<=45 days away and the runner-up >=15 days farther) the pairing is
    unambiguous — charges follow their invoice by a few days, siblings are a
    month apart. Settled (historical) candidates only auto-match here when
    allow_settled is set (match_settled + auto_match_settled)."""
    dated = [m for m in matches if m.candidate.doc_date is not None]
    if len(dated) < 2 or len(dated) != len(matches):
        return None
    dated.sort(key=lambda m: abs((tx.booking_date - m.candidate.doc_date).days))
    best, runner = dated[0], dated[1]
    best_days = abs((tx.booking_date - best.candidate.doc_date).days)
    runner_days = abs((tx.booking_date - runner.candidate.doc_date).days)
    if (
        best_days <= 45
        and runner_days - best_days >= 15
        and (not best.candidate.settled or allow_settled)
    ):
        best.explanation += " (serie mensual: fecha mas cercana)"
        return best
    return None


async def load_candidates(db: AsyncSession, tx: BankTransaction) -> list[Candidate]:
    """Open documents on the correct side (credit→invoices, debit→expenses).

    With the match_settled setting enabled, already-paid documents that have no
    reconciliation payments recorded (settled in the source system before the
    migration) are also returned, flagged settled=True."""
    cfg: ReconciliationSettings = await get_setting(db, "reconciliation")
    candidates: list[Candidate] = []
    if tx.amount > 0:
        statuses = OPEN_INVOICE_STATUSES + ((InvoiceStatus.paid,) if cfg.match_settled else ())
        stmt = (
            select(Invoice, Contact)
            .join(Contact, Contact.id == Invoice.contact_id)
            .where(Invoice.kind == InvoiceKind.invoice, Invoice.status.in_(statuses))
        )
        paid_by_id = await _paid_amounts(db, ReconTargetType.invoice)
        for invoice, contact in (await db.execute(stmt)).all():
            paid = paid_by_id.get(invoice.id, Decimal("0"))
            settled = invoice.status == InvoiceStatus.paid
            if settled and paid != 0:
                continue  # paid through real bank links: nothing left to offer
            open_amount = Decimal(invoice.total) if settled else Decimal(invoice.total) - paid
            if open_amount > 0:
                candidates.append(Candidate(
                    target_type="invoice", target_id=invoice.id,
                    document_number=invoice.full_number,
                    contact_id=contact.id, contact_name=contact.legal_name,
                    contact_iban=contact.iban, amount_open=open_amount,
                    doc_date=invoice.issue_date, settled=settled,
                ))
    else:
        statuses = (ExpenseStatus.pending,) + ((ExpenseStatus.paid,) if cfg.match_settled else ())
        stmt = (
            select(Expense, Contact)
            .outerjoin(Contact, Contact.id == Expense.contact_id)
            .where(Expense.status.in_(statuses))
        )
        paid_by_id = await _paid_amounts(db, ReconTargetType.expense)
        for expense, contact in (await db.execute(stmt)).all():
            paid = paid_by_id.get(expense.id, Decimal("0"))
            settled = expense.status == ExpenseStatus.paid
            if settled and paid != 0:
                continue
            open_amount = Decimal(expense.total) if settled else Decimal(expense.total) - paid
            if open_amount > 0:
                candidates.append(Candidate(
                    target_type="expense", target_id=expense.id,
                    document_number=expense.supplier_invoice_number,
                    contact_id=contact.id if contact else None,
                    contact_name=contact.legal_name if contact else expense.merchant,
                    contact_iban=contact.iban if contact else None,
                    amount_open=open_amount,
                    doc_date=expense.issue_date, settled=settled,
                ))
    return candidates


async def _paid_amounts(db: AsyncSession, target_type: ReconTargetType) -> dict[uuid.UUID, Decimal]:
    """All reconciliation-paid sums for one target type in a single query —
    load_candidates runs per transaction, so per-document lookups would be
    O(transactions x documents) queries on migrated datasets."""
    from sqlalchemy import func

    stmt = (
        select(Reconciliation.target_id, func.sum(Reconciliation.amount_applied))
        .where(Reconciliation.target_type == target_type)
        .group_by(Reconciliation.target_id)
    )
    return {
        row[0]: Decimal(str(row[1]))
        for row in (await db.execute(stmt)).all()
        if row[0] is not None
    }


async def paid_amount(db: AsyncSession, target_type: ReconTargetType, target_id: uuid.UUID) -> Decimal:
    from sqlalchemy import func

    stmt = select(func.coalesce(func.sum(Reconciliation.amount_applied), 0)).where(
        Reconciliation.target_type == target_type,
        Reconciliation.target_id == target_id,
    )
    return Decimal(str((await db.execute(stmt)).scalar()))


# --------------------------------------------------- ledger-liability detection


async def _payroll_candidates(db: AsyncSession, tx: BankTransaction) -> list[Candidate]:
    """Open payroll net-payable (46500000) per payslip.

    Confirming a run credits 465 with the net wages, but the actual bank payment
    never debits it, so the liability grows unbounded. Every confirmed/paid run's
    payslip whose net is not yet fully settled by a ledger reconciliation becomes
    a candidate to clear with `D 465 / C bank`. Idempotency: settled portions are
    grouped by payslip id, so an accepted payslip is never re-offered."""
    settled = await _paid_amounts(db, ReconTargetType.ledger)   # {payslip.id: Σ amount_applied}
    rows = (
        await db.execute(
            select(PayrollRun, Payslip, Employee)
            .join(Payslip, Payslip.payroll_run_id == PayrollRun.id)
            .join(Employee, Employee.id == Payslip.employee_id)
            .where(PayrollRun.status.in_((PayrollRunStatus.confirmed, PayrollRunStatus.paid)))
        )
    ).all()
    out: list[Candidate] = []
    for run, slip, emp in rows:
        open_net = Decimal(slip.net) - settled.get(slip.id, Decimal("0"))
        if open_net <= 0:
            continue
        last_day = calendar.monthrange(run.year, run.month)[1]
        out.append(Candidate(
            target_type="ledger", target_id=slip.id, account_code=NET_PAYABLE_ACCOUNT,
            ledger_kind="payroll", document_number=f"Nómina {run.month:02d}/{run.year}",
            contact_id=None, contact_name=emp.name, contact_iban=emp.iban,
            amount_open=open_net, doc_date=date(run.year, run.month, last_day),
        ))
    return out


async def _ledger_open_balances(db: AsyncSession, codes) -> dict[str, Decimal]:
    """Σ(credit − debit) per account = the outstanding liability balance. Reversal
    entries mirror their originals and cancel in the sum, so no reversed-entry
    filtering is needed. Tenant-scoped: the do_orm_execute listener injects
    WHERE organization_id on both JournalLine and JournalEntry."""
    from sqlalchemy import func

    from app.db.models.accounting import JournalEntry, JournalLine

    stmt = (
        select(JournalLine.account_code, func.sum(JournalLine.credit - JournalLine.debit))
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code.in_(tuple(codes)))
        .group_by(JournalLine.account_code)
    )
    return {code: Decimal(str(bal)) for code, bal in (await db.execute(stmt)).all()}


async def ledger_open_balance(db: AsyncSession, account_code: str) -> Decimal:
    return (await _ledger_open_balances(db, (account_code,))).get(account_code, Decimal("0"))


async def _tax_candidates(db: AsyncSession) -> list[Candidate]:
    """Open tax liabilities (IRPF 47510, CASS 47600) with an outstanding credit
    balance — accrued by payroll but never cleared by the payment to the public
    body. The balance is a lifetime accrual, so it is a cap/label only: on accept
    only the movement amount is applied (see the router)."""
    balances = await _ledger_open_balances(db, TAX_LIABILITY_ACCOUNTS)
    out: list[Candidate] = []
    for code, bal in balances.items():
        if bal <= 0:
            continue
        out.append(Candidate(
            target_type="ledger", target_id=None, account_code=code, ledger_kind="tax",
            document_number=code, contact_id=None, contact_name=_TAX_LABELS.get(code, code),
            contact_iban=None, amount_open=bal, doc_date=None,
        ))
    return out


async def _shareholder_candidates(db: AsyncSession, tx: BankTransaction) -> list[Candidate]:
    """A money-out movement to a flagged shareholder/administrator Contact that is
    not a payslip settlement is proposed as a 551 current-account draw — a loan to
    the partner: D 551 / C bank. Emitted only when the counterparty resolves to a
    flagged contact (learned by name or IBAN); the wage-vs-draw split (amount ==
    an open payslip net) is decided in evaluate_ledger."""
    tx_key = normalize_counterparty(tx.counterparty_name or tx.description)
    tx_iban = _norm(tx.counterparty_iban)
    rows = (
        await db.execute(select(Contact).where(Contact.is_shareholder.is_(True)))
    ).scalars().all()
    out: list[Candidate] = []
    for contact in rows:
        iban_hit = tx_iban and contact.iban and tx_iban == _norm(contact.iban)
        if not (iban_hit or _names_similar(tx_key, contact.legal_name)):
            continue
        out.append(Candidate(
            target_type="ledger", target_id=None, account_code=SHAREHOLDER_ACCOUNT,
            ledger_kind="shareholder", document_number=SHAREHOLDER_ACCOUNT,
            contact_id=contact.id, contact_name=contact.legal_name, contact_iban=contact.iban,
            amount_open=abs(Decimal(tx.amount)), doc_date=tx.booking_date,
        ))
    return out


async def load_ledger_candidates(db: AsyncSession, tx: BankTransaction) -> list[Candidate]:
    """Open ledger liabilities a money-out movement could settle: payroll net
    (465), tax liabilities (IRPF/CASS) and shareholder draws (551). Money-in and
    detect_ledger=False return nothing."""
    if Decimal(tx.amount) >= 0:
        return []
    cfg: ReconciliationSettings = await get_setting(db, "reconciliation")
    if not getattr(cfg, "detect_ledger", True):
        return []
    return (
        await _payroll_candidates(db, tx)
        + await _tax_candidates(db)
        + await _shareholder_candidates(db, tx)
    )


def _serialize_ledger(candidate: Candidate, score: float, explanation: str) -> dict:
    return {
        "source": "engine",
        "target_type": "ledger",
        "target_id": str(candidate.target_id) if candidate.target_id else None,
        "account_code": candidate.account_code,
        "ledger_kind": candidate.ledger_kind,
        "contact_id": str(candidate.contact_id) if candidate.contact_id else None,
        "document_number": candidate.document_number,
        "contact_name": candidate.contact_name,
        "amount_open": str(candidate.amount_open),
        "level": LEDGER_SUGGESTION_LEVEL,
        "score": round(score, 1),
        "explanation": explanation,
    }


def evaluate_ledger(
    tx: BankTransaction, ledger: list[Candidate], cfg: ReconciliationSettings
) -> list[dict]:
    """Score ledger candidates into suggestion dicts. Payroll: the net must match
    the movement amount (the hard discriminator separating a wage payment from a
    shareholder draw to the same person), plus date proximity or a name hit."""
    tx_abs = abs(Decimal(tx.amount))
    tx_key = normalize_counterparty(tx.counterparty_name or tx.description)
    haystack = f"{tx_key} {_norm(tx.counterparty_name)} {_norm(tx.description)}"
    tolerance = Decimal(str(cfg.amount_tolerance_abs))
    # A payment whose amount equals an open payslip net is a wage payment (465),
    # never a shareholder draw (551) — this is the wage-vs-draw discriminator.
    matches_payroll = any(
        c.ledger_kind == "payroll" and _amount_matches(tx_abs, c, cfg) for c in ledger
    )
    out: list[dict] = []
    for c in ledger:
        if c.ledger_kind == "payroll":
            if not _amount_matches(tx_abs, c, cfg):
                continue
            date_ok = c.doc_date is None or (
                abs((tx.booking_date - c.doc_date).days) <= LEDGER_DATE_WINDOW_DAYS
            )
            name_ok = _names_similar(tx_key, c.contact_name)
            if not (date_ok or name_ok):
                continue
            score = 92.0 if name_ok else 78.0
            out.append(_serialize_ledger(
                c, score, f"{_amount_label(tx_abs, c)}: neto de {c.document_number} ({c.contact_name})"
            ))
        elif c.ledger_kind == "tax":
            # Keyword-driven (a public-body payment); amount is a weak signal
            # since the balance is a lifetime accrual. Only propose when the
            # movement fits within the outstanding balance (rounding aside).
            keywords = _TAX_KEYWORDS.get(c.account_code, ())
            if not any(k in haystack for k in keywords):
                continue
            if tx_abs > c.amount_open + tolerance:
                continue
            out.append(_serialize_ledger(
                c, 74.0,
                f"pago a organismo público; salda {c.contact_name} "
                f"(pendiente {c.amount_open})",
            ))
        elif c.ledger_kind == "shareholder":
            if matches_payroll:
                continue        # amount matches a payslip net → it's wages, not a draw
            out.append(_serialize_ledger(
                c, 60.0,
                f"retirada de {c.contact_name} → cuenta corriente de socios (préstamo)",
            ))
    out.sort(key=lambda s: -s["score"])
    return out[:MAX_SINGLE_SUGGESTIONS]


async def close_payroll_run_if_settled(db: AsyncSession, link: Reconciliation) -> None:
    """After accepting a payroll-465 ledger match, advance the run confirmed→paid
    once every payslip's net is fully settled by ledger reconciliations. Only a
    confirmed run advances; legacy runs already marked paid are left untouched."""
    if link.account_code != NET_PAYABLE_ACCOUNT or link.target_id is None:
        return
    slip = await db.get(Payslip, link.target_id)
    if slip is None:
        return
    run = await db.get(PayrollRun, slip.payroll_run_id)
    if run is None or run.status != PayrollRunStatus.confirmed:
        return
    settled = await _paid_amounts(db, ReconTargetType.ledger)
    slips = (
        await db.execute(select(Payslip).where(Payslip.payroll_run_id == run.id))
    ).scalars().all()
    if all(Decimal(s.net) - settled.get(s.id, Decimal("0")) <= 0 for s in slips):
        run.status = PayrollRunStatus.paid


async def reopen_payroll_run_after_unmatch(db: AsyncSession, payslip_id: uuid.UUID) -> None:
    """On unmatch of a payroll-465 ledger link, reopen a rail-settled run back to
    confirmed when a payslip is open again. Must run AFTER the link is deleted and
    flushed so the settlement recompute sees the removal. Legacy runs marked paid
    without any ledger link never reach here — there is no such link to unmatch."""
    slip = await db.get(Payslip, payslip_id)
    if slip is None:
        return
    run = await db.get(PayrollRun, slip.payroll_run_id)
    if run is None or run.status != PayrollRunStatus.paid:
        return
    settled = await _paid_amounts(db, ReconTargetType.ledger)
    slips = (
        await db.execute(select(Payslip).where(Payslip.payroll_run_id == run.id))
    ).scalars().all()
    if any(Decimal(s.net) - settled.get(s.id, Decimal("0")) > 0 for s in slips):
        run.status = PayrollRunStatus.confirmed


def _amount_label(tx_abs: Decimal, candidate: Candidate) -> str:
    """Honest wording for explanations: 'exacto' only when amounts are equal."""
    diff = candidate.amount_open - tx_abs
    if diff == 0:
        return "importe exacto"
    return f"importe similar (dif. {diff:+.2f} €)"


def _amount_matches(tx_abs: Decimal, candidate: Candidate, cfg: ReconciliationSettings) -> bool:
    tolerance = max(
        Decimal(str(cfg.amount_tolerance_abs)),
        candidate.amount_open * Decimal(str(cfg.amount_tolerance_pct)) / Decimal("100"),
    )
    return abs(tx_abs - candidate.amount_open) <= tolerance


def _date_ok(tx: BankTransaction, candidate: Candidate, cfg: ReconciliationSettings) -> bool:
    if candidate.doc_date is None:
        return True
    return abs((tx.booking_date - candidate.doc_date).days) <= cfg.date_window_days * 4


def _mk_match(candidate: Candidate, level: int, score: float, explanation: str) -> Match:
    """Match factory: settled (migrated) documents are flagged in the text."""
    if candidate.settled:
        explanation = SETTLED_PREFIX + explanation
    return Match(candidate, level, score, explanation)


def evaluate(
    tx: BankTransaction,
    candidates: list[Candidate],
    cfg: ReconciliationSettings,
    alias_contact_ids: frozenset[uuid.UUID] | set[uuid.UUID] = frozenset(),
) -> Match | list[Match]:
    """Pure cascade evaluation. Returns a single Match (auto) or a list of
    suggested Matches (possibly empty). Settled candidates never auto-match
    unless auto_match_settled allows the unambiguous historical cases (unique
    level-1/2 hit, date tiebreak, single exact-amount level-3 hit)."""
    allow_settled_auto = cfg.match_settled and cfg.auto_match_settled
    tx_abs = abs(Decimal(tx.amount))
    ref = _norm(tx.structured_ref) + " " + _norm(tx.description)
    tx_iban = _norm(tx.counterparty_iban)
    tx_key = normalize_counterparty(tx.counterparty_name)

    # Level 1: document number appears in reference/description
    level1_settled: list[Match] = []
    for candidate in candidates:
        number = _norm(candidate.document_number)
        if number and len(number) >= 4 and number in ref:
            match = _mk_match(candidate, 1, 100.0, f"referencia contiene {candidate.document_number}")
            if not candidate.settled:
                return match
            level1_settled.append(match)
    if level1_settled:
        # A unique reference hit is unambiguous even for a historical document
        if allow_settled_auto and len(level1_settled) == 1:
            return level1_settled[0]
        return level1_settled

    # Level 2: exact amount + known counterparty (alias first, then IBAN/name) + date window
    level2 = []
    for candidate in candidates:
        if not _amount_matches(tx_abs, candidate, cfg) or not _date_ok(tx, candidate, cfg):
            continue
        alias_hit = candidate.contact_id is not None and candidate.contact_id in alias_contact_ids
        iban_hit = tx_iban and candidate.contact_iban and tx_iban == _norm(candidate.contact_iban)
        name_hit = _names_similar(tx_key, candidate.contact_name)
        if alias_hit or iban_hit or name_hit:
            source = "(alias)" if alias_hit else ("(IBAN)" if iban_hit else "(nombre)")
            level2.append(_mk_match(
                candidate, 2, 98.0,
                f"{_amount_label(tx_abs, candidate)} + contraparte conocida {source}",
            ))
    if len(level2) == 1 and (not level2[0].candidate.settled or allow_settled_auto):
        return level2[0]
    if level2:
        return _date_tiebreak(level2, tx, allow_settled=allow_settled_auto) or level2

    # Level 3: exact amount + date window
    level3 = [
        _mk_match(candidate, 3, 90.0, f"{_amount_label(tx_abs, candidate)} en ventana de fechas")
        for candidate in candidates
        if _amount_matches(tx_abs, candidate, cfg) and _date_ok(tx, candidate, cfg)
    ]
    # Settled docs need the EXACT amount here: without a known counterparty,
    # a within-tolerance amount alone is too weak to auto-link history.
    if len(level3) == 1 and (
        not level3[0].candidate.settled
        or (allow_settled_auto and level3[0].candidate.amount_open == tx_abs)
    ):
        return level3[0]
    if level3:
        return _date_tiebreak(level3, tx, allow_settled=allow_settled_auto) or level3

    # Level 4: fuzzy scoring
    scored: list[Match] = []
    for candidate in candidates:
        name_score = fuzz.token_set_ratio(
            f"{tx_key} {ref}",
            f"{normalize_counterparty(candidate.contact_name)} {_norm(candidate.document_number)}",
        )
        amount_delta = abs(tx_abs - candidate.amount_open)
        amount_penalty = min(float(amount_delta / max(candidate.amount_open, Decimal('1'))) * 100, 40.0)
        date_penalty = 0.0
        if candidate.doc_date is not None:
            days = abs((tx.booking_date - candidate.doc_date).days)
            date_penalty = min(days / max(cfg.date_window_days, 1) * 10, 20.0)
        score = max(name_score - amount_penalty - date_penalty, 0.0)
        if score >= cfg.suggest_threshold:
            scored.append(_mk_match(
                candidate, 4, round(score, 1),
                f"similitud {round(name_score)}% con {candidate.contact_name}",
            ))
    scored.sort(key=lambda match: match.score, reverse=True)
    if scored:
        best = scored[0]
        runner_up = scored[1].score if len(scored) > 1 else 0.0
        if (
            best.score >= cfg.fuzzy_auto_threshold
            and best.score - runner_up >= cfg.fuzzy_margin
            and not best.candidate.settled
        ):
            return best
    return scored[:5]


# ---------------------------------------------------------------- transfers


async def _transfer_counterparts(db: AsyncSession, tx: BankTransaction) -> list[BankTransaction]:
    """Unsettled movements on OTHER own accounts with the exact opposite amount
    booked within TRANSFER_DATE_WINDOW_DAYS of `tx` (tenant filter scopes the org)."""
    window = timedelta(days=TRANSFER_DATE_WINDOW_DAYS)
    stmt = (
        select(BankTransaction)
        .where(
            BankTransaction.deleted_at.is_(None),
            BankTransaction.bank_account_id != tx.bank_account_id,
            BankTransaction.amount == -Decimal(tx.amount),
            BankTransaction.status.in_((TxStatus.unmatched, TxStatus.suggested)),
            BankTransaction.booking_date >= tx.booking_date - window,
            BankTransaction.booking_date <= tx.booking_date + window,
        )
        .order_by(BankTransaction.booking_date)
    )
    return list((await db.execute(stmt)).scalars().all())


def _transfer_suggestion(other: BankTransaction) -> dict:
    return {
        "target_type": "transfer",
        "target_id": str(other.id),
        "document_number": None,
        "contact_name": other.counterparty_name or other.description,
        "amount_open": str(abs(Decimal(other.amount))),
        "level": 0,
        "score": 96.0,
        "explanation": TRANSFER_EXPLANATION,
    }


def _add_transfer_suggestion(other: BankTransaction, tx: BankTransaction) -> None:
    """Prepend a transfer suggestion pointing at `tx` on the counterpart leg."""
    existing = list(other.suggestions or [])
    if any(
        s.get("target_type") == "transfer" and s.get("target_id") == str(tx.id) for s in existing
    ):
        return
    other.suggestions = [_transfer_suggestion(tx)] + existing  # reassign: JSON column
    if other.status == TxStatus.unmatched:
        other.status = TxStatus.suggested


async def detect_transfer(db: AsyncSession, tx: BankTransaction) -> bool:
    """Internal-transfer step, run before the cascade. Returns True when the
    transaction was fully handled (auto-matched pair or suggestions written).

    Auto-match requires the pairing to be unambiguous in BOTH directions: `tx`
    has exactly one exact-amount counterpart AND that counterpart sees exactly
    one candidate (which is `tx`). Anything else only suggests, on both legs."""
    if Decimal(tx.amount) == 0:
        return False
    counterparts = await _transfer_counterparts(db, tx)
    if not counterparts:
        return False
    if len(counterparts) == 1:
        other = counterparts[0]
        if len(await _transfer_counterparts(db, other)) == 1:
            await apply_transfer(db, tx, other, MatchedBy.engine)
            return True
    tx.suggestions = [_transfer_suggestion(other) for other in counterparts]
    tx.status = TxStatus.suggested
    for other in counterparts:
        _add_transfer_suggestion(other, tx)
    return True


async def apply_transfer(
    db: AsyncSession, tx: BankTransaction, other: BankTransaction, matched_by: MatchedBy,
    user_id: uuid.UUID | None = None,
) -> None:
    """Settle both legs of an own-account transfer: one link per leg, each
    pointing at the counterpart transaction via target_id.

    Posting design (inspected in accounting.service._reconciliation_lines):
    target_type=transfer posts NOTHING — bank balances are computed from the
    transactions themselves, so a bank-to-bank journal entry would double-count.
    We still run the primary link through post_reconciliation to keep the
    posting path uniform; the counterpart link deliberately never posts, so even
    if transfers ever grow a bank-to-bank entry, the single entry on the primary
    link covers both legs and the pair cannot double-post."""
    amount = abs(Decimal(tx.amount))
    status = TxStatus.matched_auto if matched_by == MatchedBy.engine else TxStatus.matched_manual
    primary: Reconciliation | None = None
    for source, target in ((tx, other), (other, tx)):
        link = Reconciliation(
            bank_transaction_id=source.id, target_type=ReconTargetType.transfer,
            target_id=target.id, amount_applied=amount, matched_by=matched_by,
            score=100.0, explanation=TRANSFER_EXPLANATION, created_by=user_id,
        )
        db.add(link)
        primary = primary or link
        source.status = status
        source.suggestions = None
    await db.flush()
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    bank_account = await db.get(BankAccount, tx.bank_account_id)
    await accounting.post_reconciliation(db, primary, tx, bank_account)


# ------------------------------------------------------------- group matching


def resolve_counterparty_contacts(
    tx: BankTransaction,
    candidates: list[Candidate],
    alias_contact_ids: frozenset[uuid.UUID] | set[uuid.UUID] = frozenset(),
) -> set[uuid.UUID]:
    """Contacts among the candidates that plausibly ARE the transaction's
    counterparty: learned aliases first, then IBAN, then normalized name."""
    tx_iban = _norm(tx.counterparty_iban)
    tx_key = normalize_counterparty(tx.counterparty_name)
    contact_ids: set[uuid.UUID] = set()
    for candidate in candidates:
        if candidate.contact_id is None or candidate.contact_id in contact_ids:
            continue
        if candidate.contact_id in alias_contact_ids:
            contact_ids.add(candidate.contact_id)
        elif tx_iban and candidate.contact_iban and tx_iban == _norm(candidate.contact_iban):
            contact_ids.add(candidate.contact_id)
        elif _names_similar(tx_key, candidate.contact_name):
            contact_ids.add(candidate.contact_id)
    return contact_ids


def find_group_matches(
    tx: BankTransaction,
    candidates: list[Candidate],
    cfg: ReconciliationSettings,
    alias_contact_ids: frozenset[uuid.UUID] | set[uuid.UUID] = frozenset(),
) -> list[list[Candidate]]:
    """Combinations (size 2..GROUP_MAX_SIZE, newest documents first) of one
    counterparty's OPEN documents whose amounts sum to |tx.amount| within the
    amount tolerance. Settled (migrated) documents never join groups."""
    tx_abs = abs(Decimal(tx.amount))
    open_docs = [c for c in candidates if not c.settled and c.contact_id is not None]
    combos: list[list[Candidate]] = []
    for contact_id in resolve_counterparty_contacts(tx, open_docs, alias_contact_ids):
        docs = [c for c in open_docs if c.contact_id == contact_id]
        docs.sort(key=lambda c: c.doc_date or date.min, reverse=True)  # newest first
        docs = docs[:GROUP_MAX_DOCS]
        for size in range(2, GROUP_MAX_SIZE + 1):
            for combo in combinations(docs, size):
                total = sum((c.amount_open for c in combo), Decimal("0"))
                tolerance = max(
                    Decimal(str(cfg.amount_tolerance_abs)),
                    total * Decimal(str(cfg.amount_tolerance_pct)) / Decimal("100"),
                )
                if abs(tx_abs - total) <= tolerance:
                    combos.append(list(combo))
    return combos


def _group_suggestion(combo: list[Candidate]) -> dict:
    total = sum((c.amount_open for c in combo), Decimal("0"))
    return {
        "target_type": "group",
        "targets": [
            {
                "target_type": c.target_type,
                "target_id": str(c.target_id),
                "document_number": c.document_number,
                "amount_applied": str(c.amount_open),
            }
            for c in combo
        ],
        "document_number": ", ".join(c.document_number or "?" for c in combo),
        "contact_name": combo[0].contact_name,
        "amount_open": str(total),
        "level": 5,
        "score": 88.0,
        "explanation": f"pago conjunto de {len(combo)} documentos de {combo[0].contact_name}",
    }


async def apply_group_match(
    db: AsyncSession, tx: BankTransaction, combo: list[Candidate], matched_by: MatchedBy,
    user_id: uuid.UUID | None = None, amounts: list[Decimal] | None = None,
) -> None:
    """One Reconciliation link per document of the group, each posted to the
    journal individually (settled documents post nothing, see apply_match)."""
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    bank_account = await db.get(BankAccount, tx.bank_account_id)
    size = len(combo)
    for position, candidate in enumerate(combo, start=1):
        applied = amounts[position - 1] if amounts else candidate.amount_open
        target_type = (
            ReconTargetType.invoice if candidate.target_type == "invoice"
            else ReconTargetType.expense
        )
        explanation = f"pago conjunto {position}/{size} de {candidate.contact_name}"
        if candidate.settled:
            explanation = SETTLED_PREFIX + explanation + " (sin asiento)"
        link = Reconciliation(
            bank_transaction_id=tx.id, target_type=target_type,
            target_id=candidate.target_id, amount_applied=applied,
            matched_by=matched_by, score=98.0, explanation=explanation,
            created_by=user_id,
        )
        db.add(link)
        await db.flush()
        if not candidate.settled:
            await accounting.post_reconciliation(db, link, tx, bank_account)
        await _refresh_target_status(db, target_type, candidate.target_id)
    tx.status = TxStatus.matched_auto if matched_by == MatchedBy.engine else TxStatus.matched_manual
    tx.suggestions = None


# ------------------------------------------------------------------- aliases


async def alias_contact_ids(db: AsyncSession, tx: BankTransaction) -> frozenset[uuid.UUID]:
    """Contacts learned for this transaction's normalized counterparty name."""
    pattern = normalize_counterparty(tx.counterparty_name)[:255]
    if not pattern:
        return frozenset()
    rows = (
        await db.execute(select(ReconAlias.contact_id).where(ReconAlias.pattern == pattern))
    ).scalars().all()
    return frozenset(rows)


async def learn_alias(
    db: AsyncSession, counterparty_name: str | None, contact_id: uuid.UUID | None
) -> None:
    """Upsert counterparty→contact alias after a manual match. The latest
    manual decision wins on conflicting patterns."""
    pattern = normalize_counterparty(counterparty_name)[:255]
    if not pattern or contact_id is None:
        return
    existing = (
        await db.execute(select(ReconAlias).where(ReconAlias.pattern == pattern))
    ).scalars().first()
    if existing is None:
        db.add(ReconAlias(pattern=pattern, contact_id=contact_id))
    elif existing.contact_id != contact_id:
        existing.contact_id = contact_id


# ----------------------------------------------------------------- rules/run


def apply_rules(tx: BankTransaction, rules: list[ReconciliationRule]) -> dict | None:
    """Return the actions of the first matching active rule (by priority)."""
    for rule in rules:
        conditions = rule.conditions or {}
        if "sign" in conditions:
            if conditions["sign"] == "credit" and tx.amount < 0:
                continue
            if conditions["sign"] == "debit" and tx.amount > 0:
                continue
        if "amount_min" in conditions and abs(tx.amount) < Decimal(str(conditions["amount_min"])):
            continue
        if "amount_max" in conditions and abs(tx.amount) > Decimal(str(conditions["amount_max"])):
            continue
        if "bank_account_id" in conditions and str(tx.bank_account_id) != conditions["bank_account_id"]:
            continue
        if "description_regex" in conditions:
            haystack = f"{tx.description or ''} {tx.counterparty_name or ''}"
            try:
                matched = re.search(conditions["description_regex"], haystack, re.IGNORECASE)
            except re.error:
                # Rule creation validates the pattern; a legacy bad pattern must
                # not 500 the whole reconciliation pass — just skip the rule.
                continue
            if not matched:
                continue
        return {"rule_id": rule.id, **(rule.actions or {})}
    return None


async def _apply_set_category(db: AsyncSession, tx: BankTransaction, raw_id) -> None:
    """Rule action "set_category": tag the movement with a spending category.
    Unknown/foreign/malformed ids are ignored silently — a stale rule must
    never break a reconciliation run."""
    try:
        category_id = uuid.UUID(str(raw_id))
    except (ValueError, TypeError):
        return
    category = await db.get(Category, category_id)  # tenant-filtered lookup
    if category is not None:
        tx.category_id = category.id


def _serialize_match(match: Match) -> dict:
    return {
        "target_type": match.candidate.target_type,
        "target_id": str(match.candidate.target_id),
        "document_number": match.candidate.document_number,
        "contact_name": match.candidate.contact_name,
        "amount_open": str(match.candidate.amount_open),
        "level": match.level,
        "score": match.score,
        "explanation": match.explanation,
    }


async def run_for_transaction(db: AsyncSession, tx: BankTransaction) -> None:
    """Evaluate one transaction: apply rules, then transfer detection, then the
    cascade (plus grouped matching); persist the result."""
    if tx.status in (TxStatus.matched_auto, TxStatus.matched_manual, TxStatus.excluded):
        return  # e.g. already settled as the counterpart of a transfer this run
    cfg: ReconciliationSettings = await get_setting(db, "reconciliation")

    rules = (
        await db.execute(
            select(ReconciliationRule)
            .where(ReconciliationRule.is_active.is_(True))
            .order_by(ReconciliationRule.priority)
        )
    ).scalars().all()
    actions = apply_rules(tx, list(rules))
    if actions:
        if actions.get("set_category"):
            await _apply_set_category(db, tx, actions["set_category"])
        if actions.get("auto_exclude"):
            tx.status = TxStatus.excluded
            return
        if actions.get("writeoff_kind"):
            link = Reconciliation(
                bank_transaction_id=tx.id, target_type=ReconTargetType.writeoff,
                writeoff_kind=actions["writeoff_kind"],
                writeoff_category_id=(
                    uuid.UUID(actions["set_category_id"]) if actions.get("set_category_id") else None
                ),
                amount_applied=abs(Decimal(tx.amount)),
                matched_by=MatchedBy.rule, rule_id=actions["rule_id"],
                explanation="regla: write-off",
            )
            db.add(link)
            await db.flush()
            # Post the journal entry like every other reconciliation path
            from app.modules.accounting import service as accounting_service

            bank_account = await db.get(BankAccount, tx.bank_account_id)
            await accounting_service.post_reconciliation(db, link, tx, bank_account)
            tx.status = TxStatus.matched_auto
            return

    if cfg.detect_transfers and await detect_transfer(db, tx):
        return

    candidates = await load_candidates(db, tx)
    aliases = await alias_contact_ids(db, tx)
    result = evaluate(tx, candidates, cfg, aliases)

    if isinstance(result, Match):
        await apply_match(db, tx, result, MatchedBy.engine)
        return

    # Rank single-doc suggestions by usefulness: exact amount beats
    # within-tolerance, matching counterparty beats a stranger, then closest
    # date. Recurring same-amount charges otherwise flood the list, so cap it.
    tx_abs = abs(Decimal(tx.amount))
    tx_key = normalize_counterparty(tx.counterparty_name or tx.description)

    def _rank(match: Match) -> tuple:
        candidate = match.candidate
        exact = candidate.amount_open == tx_abs
        name_hit = _names_similar(tx_key, candidate.contact_name)
        days = (
            abs((tx.booking_date - candidate.doc_date).days)
            if candidate.doc_date else 9999
        )
        amount_diff = abs(candidate.amount_open - tx_abs)
        return (not exact, not name_hit, amount_diff, days, -match.score)

    result = sorted(result, key=_rank)[:MAX_SINGLE_SUGGESTIONS]
    suggestions = [_serialize_match(match) for match in result]
    if cfg.group_matching:
        combos = find_group_matches(tx, candidates, cfg, aliases)
        tx_abs = abs(Decimal(tx.amount))
        if len(combos) == 1 and sum((c.amount_open for c in combos[0]), Decimal("0")) == tx_abs:
            # Exact sum AND unique combination → safe to auto-match
            await apply_group_match(db, tx, combos[0], MatchedBy.engine)
            return
        suggestions = [_group_suggestion(combo) for combo in combos[:GROUP_MAX_SUGGESTIONS]] + suggestions
    # No confident document match: offer open ledger liabilities (payroll net,
    # …) this money-out movement could settle. Appended AFTER document/group rows
    # so a real document always ranks first; never auto-matched.
    ledger = await load_ledger_candidates(db, tx)
    if ledger:
        suggestions = suggestions + evaluate_ledger(tx, ledger, cfg)
    # Preserve AI suggestions from the separate budget-gated pass, but don't let
    # them add noise: keep actionable AI write-offs and the idempotency skip
    # markers always; drop the low-value AI advisory notes once the deterministic
    # engine itself produced a real suggestion for this movement.
    ai_rows = [s for s in (tx.suggestions or []) if (s or {}).get("source") == "ai"]
    ai_keep = [
        s for s in ai_rows
        if s.get("target_type") == "writeoff" or s.get("skip") or not suggestions
    ]
    suggestions = suggestions + ai_keep
    tx.suggestions = suggestions or None
    # Hidden "skip" markers (AI analyzed, nothing actionable) don't count as a
    # suggestion for status: a movement with only a marker stays unmatched.
    visible = [s for s in suggestions if not (s or {}).get("skip")]
    tx.status = TxStatus.suggested if visible else TxStatus.unmatched


async def apply_match(
    db: AsyncSession, tx: BankTransaction, match: Match, matched_by: MatchedBy,
    user_id: uuid.UUID | None = None,
) -> None:
    """Create the reconciliation link, post it to the journal and update the
    document payment status.

    Settled (migrated) documents skip the journal posting entirely: the payment
    was already booked in the source system, so posting again would corrupt the
    books. The link's explanation records it."""
    tx_abs = abs(Decimal(tx.amount))
    applied = min(tx_abs, match.candidate.amount_open)
    target_type = (
        ReconTargetType.invoice if match.candidate.target_type == "invoice"
        else ReconTargetType.expense
    )
    explanation = match.explanation
    if match.candidate.settled:
        if not explanation.startswith(SETTLED_PREFIX):
            explanation = SETTLED_PREFIX + explanation
        explanation = f"{explanation} (sin asiento)"[:255]
    link = Reconciliation(
        bank_transaction_id=tx.id, target_type=target_type,
        target_id=match.candidate.target_id, amount_applied=applied,
        matched_by=matched_by, score=match.score, explanation=explanation,
        created_by=user_id,
    )
    db.add(link)
    tx.status = TxStatus.matched_auto if matched_by == MatchedBy.engine else TxStatus.matched_manual
    tx.suggestions = None
    await db.flush()
    if not match.candidate.settled:
        # Lazy import to avoid module cycles
        from app.modules.accounting import service as accounting

        bank_account = await db.get(BankAccount, tx.bank_account_id)
        await accounting.post_reconciliation(db, link, tx, bank_account)
    await _refresh_target_status(db, target_type, match.candidate.target_id)


async def _refresh_target_status(
    db: AsyncSession, target_type: ReconTargetType, target_id: uuid.UUID
) -> None:
    paid = await paid_amount(db, target_type, target_id)
    if target_type == ReconTargetType.invoice:
        invoice = await db.get(Invoice, target_id)
        if invoice is None:
            return
        if paid >= Decimal(invoice.total):
            invoice.status = InvoiceStatus.paid
        elif paid > 0:
            invoice.status = InvoiceStatus.partially_paid
    else:
        expense = await db.get(Expense, target_id)
        if expense is None:
            return
        if paid >= Decimal(expense.total):
            expense.status = ExpenseStatus.paid
