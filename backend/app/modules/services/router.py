"""Service/product catalog: reusable line items for invoices and quotes."""

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import ConflictError, NotFoundError
from app.db.models.services import Service
from app.db.models.users import User, UserRole
from app.db.session import get_db

router = APIRouter(prefix="/services", tags=["services"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)


class ServiceIn(BaseModel):
    code: str | None = None
    name: str
    description: str | None = None
    unit_price: Decimal = Field(default=Decimal("0"), ge=0)
    tax_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    active: bool = True


class ServiceOut(ServiceIn):
    id: uuid.UUID
    model_config = {"from_attributes": True}


async def _load(db: AsyncSession, service_id: uuid.UUID) -> Service:
    svc = await db.get(Service, service_id)
    if svc is None:
        raise NotFoundError("Service not found")
    return svc


async def _assert_code_free(
    db: AsyncSession, code: str | None, exclude_id: uuid.UUID | None = None
) -> None:
    """Optional SKU codes must stay unique across the catalog."""
    if not code:
        return
    stmt = select(Service.id).where(Service.code == code)
    if exclude_id is not None:
        stmt = stmt.where(Service.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise ConflictError(f"A service with code '{code}' already exists")


@router.get("", response_model=list[ServiceOut])
async def list_services(
    q: str | None = Query(default=None, description="search in name / code"),
    active: bool | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Service).order_by(Service.name)
    if active is not None:
        stmt = stmt.where(Service.active == active)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Service.name.ilike(like), Service.code.ilike(like)))
    return (await db.execute(stmt)).scalars().all()


@router.get("/{service_id}", response_model=ServiceOut)
async def get_service(
    service_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    return await _load(db, service_id)


@router.post("", response_model=ServiceOut, status_code=201)
async def create_service(
    body: ServiceIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    await _assert_code_free(db, body.code)
    svc = Service(**body.model_dump())
    db.add(svc)
    await db.flush()
    await audit(db, user_id=user.id, entity="service", entity_id=svc.id, action="create",
                after={"name": svc.name, "code": svc.code})
    await db.commit()
    return svc


@router.put("/{service_id}", response_model=ServiceOut)
async def update_service(
    service_id: uuid.UUID, body: ServiceIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    svc = await _load(db, service_id)
    await _assert_code_free(db, body.code, exclude_id=svc.id)
    before = {"name": svc.name, "code": svc.code, "unit_price": str(svc.unit_price)}
    for field, value in body.model_dump().items():
        setattr(svc, field, value)
    await audit(db, user_id=user.id, entity="service", entity_id=svc.id, action="update",
                before=before, after={"name": svc.name, "code": svc.code,
                                      "unit_price": str(svc.unit_price)})
    await db.commit()
    return svc


@router.post("/{service_id}/archive", response_model=ServiceOut)
async def archive_service(
    service_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    svc = await _load(db, service_id)
    svc.active = False
    await audit(db, user_id=user.id, entity="service", entity_id=svc.id, action="archive")
    await db.commit()
    return svc
