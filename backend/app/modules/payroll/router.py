"""Payroll endpoints (Andorra: CASS + IRPF): employee registry, monthly runs
with generated payslips, aggregate journal posting on confirm and payslip
documents (uploaded or generated PDFs)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.core.storage import read_bytes, store_bytes
from app.db.base import utcnow
from app.db.models.documents import Document
from app.db.models.payroll import Employee, PayrollRun, PayrollRunStatus, Payslip
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.payroll import service
from app.modules.payroll.pdf import render_payslip_pdf

router = APIRouter(prefix="/payroll", tags=["payroll"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)


# ---------------------------------------------------------------- employees


class EmployeeIn(BaseModel):
    name: str
    tax_id: str | None = None        # NRT / passport
    cass_number: str | None = None
    email: EmailStr | None = None
    iban: str | None = None
    position: str | None = None
    # Panel user behind this employee: what lets them log their own hours
    user_id: uuid.UUID | None = None
    gross_monthly: Decimal = Field(default=Decimal("0"), ge=0)
    # Override of the derived cost per hour used for project profitability
    hourly_cost: Decimal | None = Field(default=None, ge=0)
    irpf_pct: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    cass_employee_pct: Decimal = Field(default=Decimal("6.5"), ge=0, le=100)
    cass_employer_pct: Decimal = Field(default=Decimal("15.5"), ge=0, le=100)
    hired_at: date | None = None
    terminated_at: date | None = None
    notes: str | None = None


class EmployeeOut(EmployeeIn):
    id: uuid.UUID
    active: bool
    model_config = {"from_attributes": True}


async def _load_employee(db: AsyncSession, employee_id: uuid.UUID) -> Employee:
    employee = await db.get(Employee, employee_id)
    if employee is None:
        raise NotFoundError("Employee not found")
    return employee


async def _assert_user_free(
    db: AsyncSession, user_id: uuid.UUID | None, exclude_id: uuid.UUID | None = None
) -> None:
    """One panel user maps to at most one employee per organization: time
    tracking resolves "my hours" through this link and two matches would be
    ambiguous. Enforced here rather than with a unique index, which would have
    to be partial to allow many NULLs."""
    if user_id is None:
        return
    stmt = select(Employee.id).where(Employee.user_id == user_id)
    if exclude_id is not None:
        stmt = stmt.where(Employee.id != exclude_id)
    if (await db.execute(stmt)).scalars().first() is not None:
        raise ConflictError("Ese usuario ya está enlazado a otro empleado")


@router.get("/employees", response_model=list[EmployeeOut])
async def list_employees(
    include_inactive: bool = False,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Employee).order_by(Employee.name)
    if not include_inactive:
        stmt = stmt.where(Employee.active.is_(True))
    return (await db.execute(stmt)).scalars().all()


@router.post("/employees", response_model=EmployeeOut, status_code=201)
async def create_employee(
    body: EmployeeIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    await _assert_user_free(db, body.user_id)
    employee = Employee(**body.model_dump())
    db.add(employee)
    await db.flush()
    await audit(db, user_id=user.id, entity="employee", entity_id=employee.id, action="create",
                after={"name": employee.name, "gross_monthly": str(employee.gross_monthly)})
    await db.commit()
    return employee


@router.put("/employees/{employee_id}", response_model=EmployeeOut)
async def update_employee(
    employee_id: uuid.UUID, body: EmployeeIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    employee = await _load_employee(db, employee_id)
    await _assert_user_free(db, body.user_id, exclude_id=employee.id)
    # IBAN changes on payroll are a classic fraud signal — keep them auditable
    before = {"name": employee.name, "iban": employee.iban,
              "gross_monthly": str(employee.gross_monthly)}
    for field, value in body.model_dump().items():
        setattr(employee, field, value)
    await audit(db, user_id=user.id, entity="employee", entity_id=employee.id, action="update",
                before=before, after={"name": employee.name, "iban": employee.iban,
                                      "gross_monthly": str(employee.gross_monthly)})
    await db.commit()
    return employee


@router.post("/employees/{employee_id}/deactivate", response_model=EmployeeOut)
async def deactivate_employee(
    employee_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Deactivated employees keep their history but are excluded from new runs."""
    employee = await _load_employee(db, employee_id)
    employee.active = False
    if employee.terminated_at is None:
        employee.terminated_at = date.today()
    await audit(db, user_id=user.id, entity="employee", entity_id=employee.id, action="deactivate")
    await db.commit()
    return employee


# --------------------------------------------------------------------- runs


class PayslipOut(BaseModel):
    id: uuid.UUID
    employee_id: uuid.UUID
    employee_name: str | None
    gross: Decimal
    irpf_amount: Decimal
    cass_employee: Decimal
    cass_employer: Decimal
    net: Decimal
    document_id: uuid.UUID | None
    notes: str | None


class RunSummaryOut(BaseModel):
    id: uuid.UUID
    year: int
    month: int
    status: PayrollRunStatus
    employees: int
    gross_total: Decimal
    irpf_total: Decimal
    cass_total: Decimal
    net_total: Decimal
    confirmed_at: datetime | None


class RunDetailOut(RunSummaryOut):
    notes: str | None
    payslips: list[PayslipOut]


class RunCreateIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)


async def _load_run(db: AsyncSession, run_id: uuid.UUID) -> PayrollRun:
    run = (await db.execute(
        select(PayrollRun).options(selectinload(PayrollRun.payslips))
        .where(PayrollRun.id == run_id)
    )).scalar_one_or_none()
    if run is None:
        raise NotFoundError("Payroll run not found")
    return run


async def _employee_names(db: AsyncSession, employee_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not employee_ids:
        return {}
    rows = (await db.execute(
        select(Employee.id, Employee.name).where(Employee.id.in_(employee_ids))
    )).all()
    return dict(rows)


def _summary_fields(run: PayrollRun) -> dict:
    totals = service.run_totals(run.payslips)
    return {
        "id": run.id, "year": run.year, "month": run.month, "status": run.status,
        "employees": len(run.payslips), "gross_total": totals["gross_total"],
        "irpf_total": totals["irpf_total"], "cass_total": totals["cass_total"],
        "net_total": totals["net_total"], "confirmed_at": run.confirmed_at,
    }


def _payslip_out(payslip: Payslip, employee_name: str | None) -> PayslipOut:
    return PayslipOut(
        id=payslip.id, employee_id=payslip.employee_id, employee_name=employee_name,
        gross=payslip.gross, irpf_amount=payslip.irpf_amount,
        cass_employee=payslip.cass_employee, cass_employer=payslip.cass_employer,
        net=payslip.net, document_id=payslip.document_id, notes=payslip.notes,
    )


async def _run_detail(db: AsyncSession, run: PayrollRun) -> RunDetailOut:
    names = await _employee_names(db, {slip.employee_id for slip in run.payslips})
    ordered = sorted(run.payslips, key=lambda slip: (names.get(slip.employee_id) or "", slip.id))
    return RunDetailOut(
        **_summary_fields(run), notes=run.notes,
        payslips=[_payslip_out(slip, names.get(slip.employee_id)) for slip in ordered],
    )


@router.get("/runs", response_model=list[RunSummaryOut])
async def list_runs(
    year: int | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(PayrollRun).options(selectinload(PayrollRun.payslips))
        .order_by(PayrollRun.year.desc(), PayrollRun.month.desc())
    )
    if year is not None:
        stmt = stmt.where(PayrollRun.year == year)
    runs = (await db.execute(stmt)).scalars().all()
    return [RunSummaryOut(**_summary_fields(run)) for run in runs]


@router.post("/runs", response_model=RunDetailOut, status_code=201)
async def create_run(
    body: RunCreateIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Generate the month's draft run with one payslip per active employee,
    computed from each contract's gross and CASS/IRPF percentages."""
    existing = (await db.execute(
        select(PayrollRun.id).where(PayrollRun.year == body.year, PayrollRun.month == body.month)
    )).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"Payroll run for {body.month:02d}/{body.year} already exists")

    employees = (await db.execute(
        select(Employee).where(Employee.active.is_(True)).order_by(Employee.name)
    )).scalars().all()
    run = PayrollRun(
        year=body.year, month=body.month, created_by=user.id,
        payslips=[service.payslip_for(employee) for employee in employees],
    )
    db.add(run)
    await db.flush()
    await audit(db, user_id=user.id, entity="payroll_run", entity_id=run.id, action="create",
                after={"year": run.year, "month": run.month, "payslips": len(run.payslips)})
    await db.commit()
    return await _run_detail(db, await _load_run(db, run.id))


@router.get("/runs/{run_id}", response_model=RunDetailOut)
async def get_run(
    run_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    return await _run_detail(db, await _load_run(db, run_id))


class PayslipEditIn(BaseModel):
    gross: Decimal = Field(ge=0)
    irpf_amount: Decimal = Field(ge=0)
    cass_employee: Decimal = Field(ge=0)
    cass_employer: Decimal = Field(ge=0)
    notes: str | None = None


@router.put("/runs/{run_id}/payslips/{payslip_id}", response_model=PayslipOut)
async def update_payslip(
    run_id: uuid.UUID, payslip_id: uuid.UUID, body: PayslipEditIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Manual amount override while the run is a draft. The net is always
    recomputed server-side as gross - IRPF - employee CASS."""
    run = await db.get(PayrollRun, run_id)
    if run is None:
        raise NotFoundError("Payroll run not found")
    payslip = await db.get(Payslip, payslip_id)
    if payslip is None or payslip.payroll_run_id != run_id:
        raise NotFoundError("Payslip not found in this run")
    if run.status != PayrollRunStatus.draft:
        raise InvalidStateError("Payslips can only be edited while the run is a draft")

    before = {"gross": str(payslip.gross), "net": str(payslip.net)}
    payslip.gross = service.round2(body.gross)
    payslip.irpf_amount = service.round2(body.irpf_amount)
    payslip.cass_employee = service.round2(body.cass_employee)
    payslip.cass_employer = service.round2(body.cass_employer)
    payslip.net = payslip.gross - payslip.irpf_amount - payslip.cass_employee
    payslip.notes = body.notes
    if payslip.net < Decimal("0"):
        raise InvalidStateError("Deductions cannot exceed the gross salary")
    await audit(db, user_id=user.id, entity="payslip", entity_id=payslip.id, action="update",
                before=before, after={"gross": str(payslip.gross), "net": str(payslip.net)})
    await db.commit()
    employee = await db.get(Employee, payslip.employee_id)
    return _payslip_out(payslip, employee.name if employee else None)


# --------------------------------------------------------------- lifecycle


@router.post("/runs/{run_id}/confirm", response_model=RunDetailOut)
async def confirm_run(
    run_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Freeze the payslips and post the month's aggregate journal entry."""
    run = await _load_run(db, run_id)
    if run.status != PayrollRunStatus.draft:
        raise InvalidStateError("Only draft payroll runs can be confirmed")
    if not run.payslips:
        raise InvalidStateError("Cannot confirm a payroll run without payslips")
    entry = await service.post_run_entry(db, run)
    run.status = PayrollRunStatus.confirmed
    run.confirmed_at = utcnow()
    await audit(db, user_id=user.id, entity="payroll_run", entity_id=run.id, action="confirm",
                after={"entry_year": entry.year, "entry_number": entry.entry_number})
    await db.commit()
    return await _run_detail(db, run)


@router.post("/runs/{run_id}/unconfirm", response_model=RunDetailOut)
async def unconfirm_run(
    run_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Reverse the posted entry (mirror reversal) and reopen the run as draft.
    Paid runs cannot be unconfirmed."""
    run = await _load_run(db, run_id)
    if run.status != PayrollRunStatus.confirmed:
        raise InvalidStateError("Only confirmed (unpaid) payroll runs can be unconfirmed")
    await service.reverse_run_entries(db, run)
    run.status = PayrollRunStatus.draft
    run.confirmed_at = None
    await audit(db, user_id=user.id, entity="payroll_run", entity_id=run.id, action="unconfirm")
    await db.commit()
    return await _run_detail(db, run)


@router.post("/runs/{run_id}/mark-paid", response_model=RunDetailOut)
async def mark_run_paid(
    run_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    run = await _load_run(db, run_id)
    if run.status != PayrollRunStatus.confirmed:
        raise InvalidStateError("Only confirmed payroll runs can be marked as paid")
    run.status = PayrollRunStatus.paid
    await audit(db, user_id=user.id, entity="payroll_run", entity_id=run.id, action="mark_paid")
    await db.commit()
    return await _run_detail(db, run)


# ---------------------------------------------------- payslip documents/PDF


async def _load_payslip(db: AsyncSession, payslip_id: uuid.UUID) -> Payslip:
    payslip = await db.get(Payslip, payslip_id)
    if payslip is None:
        raise NotFoundError("Payslip not found")
    return payslip


@router.post("/payslips/{payslip_id}/upload", response_model=PayslipOut)
async def upload_payslip_document(
    payslip_id: uuid.UUID, file: UploadFile,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Attach an externally produced payslip PDF (e.g. from the gestoría)."""
    payslip = await _load_payslip(db, payslip_id)
    data = await file.read()
    if not data:
        raise InvalidStateError("Uploaded file is empty")
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "File exceeds 20 MB")
    if (file.content_type or "application/pdf") not in (
        "application/pdf", "image/png", "image/jpeg"
    ):
        raise HTTPException(422, "Payslip must be a PDF, PNG or JPEG")
    suffix = Path(file.filename or "").suffix.lower() or ".pdf"
    sha, path = store_bytes(data, suffix=suffix)
    # Content is content-addressed: reuse the metadata row for identical bytes
    doc = (await db.execute(select(Document).where(Document.sha256 == sha))).scalar_one_or_none()
    if doc is None:
        doc = Document(
            sha256=sha, storage_path=path, mime=file.content_type or "application/pdf",
            size=len(data), original_filename=file.filename, uploaded_by=user.id,
        )
        db.add(doc)
        await db.flush()
    payslip.document_id = doc.id
    await audit(db, user_id=user.id, entity="payslip", entity_id=payslip.id,
                action="upload_document",
                after={"document_id": str(doc.id), "filename": file.filename})
    await db.commit()
    employee = await db.get(Employee, payslip.employee_id)
    return _payslip_out(payslip, employee.name if employee else None)


@router.get("/payslips/{payslip_id}/document")
async def get_payslip_document(
    payslip_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Serve the attached payslip document bytes."""
    payslip = await _load_payslip(db, payslip_id)
    if payslip.document_id is None:
        raise NotFoundError("Payslip has no attached document")
    doc = await db.get(Document, payslip.document_id)
    if doc is None:
        raise NotFoundError("Document not found")
    # Sanitize the filename (strip quotes/CR/LF) to avoid header injection, and
    # serve as an attachment so a stored file is never rendered inline.
    safe_name = "".join(
        c for c in (doc.original_filename or "payslip.pdf") if c not in '"\r\n'
    )[:120]
    headers = {"Content-Disposition": f'attachment; filename="{safe_name}"'}
    return Response(read_bytes(doc.storage_path), media_type=doc.mime, headers=headers)


@router.get("/payslips/{payslip_id}/pdf")
async def get_payslip_pdf(
    payslip_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Generate the payslip PDF on the fly (WeasyPrint; 422 when the system
    libraries are unavailable)."""
    payslip = await _load_payslip(db, payslip_id)
    run = await db.get(PayrollRun, payslip.payroll_run_id)
    employee = await db.get(Employee, payslip.employee_id)
    if run is None or employee is None:
        raise NotFoundError("Payslip run or employee not found")
    pdf_bytes = await render_payslip_pdf(db, run, employee, payslip)
    return Response(pdf_bytes, media_type="application/pdf")
