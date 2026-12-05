"""First-boot seeds: everything created here is editable from the panel.

Idempotent — safe to run on every startup. Creates:
- admin user (credentials printed once, dev only unless env-provided)
- Andorran IGI tax rates + a couple of base categories
- default invoice/credit-note number series
- built-in CSV import profiles (Wise, Revolut, N26, generic)
- feature flags
"""

import os
import secrets

import structlog
from sqlalchemy import func, select

from app.core.security import hash_password
from app.db.models.accounting import AccountKind, ChartAccount
from app.db.models.banking import ImportProfile
from app.db.models.catalog import Category, CategoryKind, NumberSeries, SeriesDocType, Tax, TaxKind
from app.db.models.orgs import Organization, OrganizationKind, OrganizationMember
from app.db.models.paymethods import PaymentMethod, PaymentMethodKind
from app.db.models.settings import FeatureFlag
from app.db.models.users import User, UserRole
from app.db.session import async_session
from app.db.tenancy import tenant_context
from app.modules.banking.importer import BUILTIN_PROFILES

log = structlog.get_logger()

DEFAULT_FLAGS = ["email_ingestion", "ai_extraction", "recon_suggestions", "reminders"]

IGI_RATES = [
    ("IGI general 4,5%", "4.5", True),
    ("IGI reducido 1%", "1", False),
    ("IGI especial 2,5%", "2.5", False),
    ("IGI incrementado 9,5%", "9.5", False),
    ("Exento 0%", "0", False),
]

# name, kind, is_default
DEFAULT_PAYMENT_METHODS = [
    ("Transferencia bancaria", PaymentMethodKind.transfer, True),
    ("Tarjeta", PaymentMethodKind.card, False),
    ("Domiciliación bancaria", PaymentMethodKind.direct_debit, False),
    ("PayPal", PaymentMethodKind.paypal, False),
    ("Efectivo", PaymentMethodKind.cash, False),
]

PERSONAL_CATEGORIES = [
    ("Vivienda", CategoryKind.expense, None),
    ("Supermercado", CategoryKind.expense, None),
    ("Restaurantes", CategoryKind.expense, None),
    ("Transporte", CategoryKind.expense, None),
    ("Suscripciones", CategoryKind.expense, None),
    ("Salud", CategoryKind.expense, None),
    ("Ocio", CategoryKind.expense, None),
    ("Viajes", CategoryKind.expense, None),
    ("Regalos", CategoryKind.expense, None),
    ("Vehículo", CategoryKind.expense, None),
    ("Gasolina", CategoryKind.expense, None),
    ("Parkings", CategoryKind.expense, None),
    ("Taller", CategoryKind.expense, None),
    ("Compras", CategoryKind.expense, None),
    ("Ropa y calzado", CategoryKind.expense, None),
    ("Hogar", CategoryKind.expense, None),
    ("Tecnología", CategoryKind.expense, None),
    ("Telefonía e internet", CategoryKind.expense, None),
    ("Seguros", CategoryKind.expense, None),
    ("Impuestos y tasas", CategoryKind.expense, None),
    ("Seguridad social", CategoryKind.expense, None),
    ("Comisiones bancarias", CategoryKind.expense, None),
    ("Educación", CategoryKind.expense, None),
    ("Deporte", CategoryKind.expense, None),
    ("Cuidado personal", CategoryKind.expense, None),
    ("Mascotas", CategoryKind.expense, None),
    ("Tabaco", CategoryKind.expense, None),
    ("Efectivo", CategoryKind.expense, None),
    ("Donaciones", CategoryKind.expense, None),
    ("Inversiones", CategoryKind.expense, None),
    ("Otros gastos", CategoryKind.expense, None),
    ("Nómina", CategoryKind.income, None),
    ("Reembolsos", CategoryKind.income, None),
    ("Intereses y dividendos", CategoryKind.income, None),
    ("Otros ingresos", CategoryKind.income, None),
]

BASE_CATEGORIES = [
    ("Ventas", CategoryKind.income, "70000000"),
    ("Servicios", CategoryKind.income, "70500000"),
    ("Software y SaaS", CategoryKind.expense, "62900000"),
    ("Infraestructura y hosting", CategoryKind.expense, "62900000"),
    ("Gestoría y profesionales", CategoryKind.expense, "62300000"),
    ("Gastos bancarios", CategoryKind.expense, "62600000"),
    ("Diferencias de cambio", CategoryKind.expense, "66800000"),
    ("Suministros", CategoryKind.expense, "62800000"),
    ("Viajes y dietas", CategoryKind.expense, "62900000"),
    ("Otros gastos", CategoryKind.expense, "62900000"),
]

# PGC-style chart (compact). code, name, kind
CHART_OF_ACCOUNTS = [
    ("40000000", "Proveedores", AccountKind.liability),
    ("43000000", "Clientes", AccountKind.asset),
    ("46500000", "Remuneraciones pendientes de pago", AccountKind.liability),
    ("47200000", "IGI soportado", AccountKind.asset),
    ("47510000", "Retenciones IRPF acreedoras", AccountKind.liability),
    ("47600000", "CASS acreedora", AccountKind.liability),
    ("47700000", "IGI repercutido", AccountKind.liability),
    ("55100000", "Socios y administradores, cuenta corriente", AccountKind.asset),
    ("57000000", "Caja", AccountKind.asset),
    ("57200000", "Bancos", AccountKind.asset),
    ("62100000", "Arrendamientos", AccountKind.expense),
    ("62300000", "Servicios profesionales", AccountKind.expense),
    ("62500000", "Primas de seguros", AccountKind.expense),
    ("62600000", "Servicios bancarios", AccountKind.expense),
    ("62700000", "Publicidad y RRPP", AccountKind.expense),
    ("62800000", "Suministros", AccountKind.expense),
    ("62900000", "Otros servicios", AccountKind.expense),
    ("64000000", "Sueldos y salarios", AccountKind.expense),
    ("64200000", "Seguridad Social (CASS) a cargo de la empresa", AccountKind.expense),
    ("66800000", "Diferencias negativas de cambio", AccountKind.expense),
    ("70000000", "Ventas de mercaderías", AccountKind.income),
    ("70500000", "Prestación de servicios", AccountKind.income),
    ("76800000", "Diferencias positivas de cambio", AccountKind.income),
]


async def run_seeds() -> None:
    """Bootstrap: admin user, default organization, memberships; then the
    per-organization defaults for every organization."""
    async with async_session() as db:
        # Admin user
        admin_email = os.environ.get("CUBEBOOKS_ADMIN_EMAIL", "admin@example.com")
        user_count = (await db.execute(select(func.count()).select_from(User))).scalar()
        if user_count == 0:
            password = os.environ.get("CUBEBOOKS_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
            db.add(User(email=admin_email, name="Admin", role=UserRole.admin,
                        is_superadmin=True, password_hash=hash_password(password)))
            # Printed once on first boot; change it right after logging in
            log.warning("seed.admin_created", email=admin_email, password=password)
            await db.flush()

        # The bootstrap admin is the platform superadmin. Flip the flag on
        # existing rows too so already-deployed instances heal on boot.
        bootstrap = (await db.execute(
            select(User).where(User.email == admin_email)
        )).scalar_one_or_none()
        if bootstrap is not None and not bootstrap.is_superadmin:
            bootstrap.is_superadmin = True
            log.info("seed.superadmin_flag_set", email=admin_email)

        # Default organization for the very first boot only. On a fresh install
        # we also enroll every existing user (in practice just the bootstrap
        # admin, the only user that predates any organization) as a member.
        #
        # Once organizations exist, users belong ONLY to the orgs they create or
        # are invited into — they must NOT be auto-added to the oldest org on
        # every reboot. Doing so used to back-fill every user in the system into
        # the first organization, leaking unrelated accounts across tenants.
        org_count = (await db.execute(select(func.count()).select_from(Organization))).scalar()
        created_org_id = None
        if org_count == 0:
            org = Organization(name=os.environ.get("CUBEBOOKS_DEFAULT_ORG", "Mi Empresa"))
            db.add(org)
            await db.flush()
            created_org_id = org.id
            log.info("seed.default_org_created", name=org.name)

            users = (await db.execute(select(User))).scalars().all()
            for user in users:
                db.add(OrganizationMember(
                    organization_id=org.id, user_id=user.id, role=user.role,
                ))
                if user.active_organization_id is None:
                    user.active_organization_id = org.id
        await db.commit()

        organizations = (await db.execute(select(Organization))).scalars().all()

    for organization in organizations:
        with tenant_context(organization.id):
            async with async_session() as db:
                # Default categories only for the organization created just
                # above: an existing one with none has deleted them on purpose
                # and must not get them back on every restart.
                await seed_organization(
                    db, kind=organization.kind,
                    seed_categories=organization.id == created_org_id,
                )
                await db.commit()


async def seed_organization(
    db, kind: OrganizationKind = OrganizationKind.business, *, seed_categories: bool = True
) -> None:
    """Per-organization defaults, branched by organization kind.

    Idempotent; must run inside tenant_context(org_id) — every query here is
    auto-scoped by the tenancy listener and inserts default organization_id.
    Also called when a new organization is created from the panel.

    `seed_categories` is False on the per-boot pass over existing organizations:
    categories can be deleted from the panel, so "has none" does not mean
    "never seeded" there."""
    if kind == OrganizationKind.personal:
        await _seed_personal(db, seed_categories=seed_categories)
        return
    if True:
        # Taxes
        tax_count = (await db.execute(select(func.count()).select_from(Tax))).scalar()
        if tax_count == 0:
            for name, rate, is_default in IGI_RATES:
                db.add(Tax(name=name, rate=rate, kind=TaxKind.igi, is_default=is_default))

        # Categories
        category_count = (await db.execute(select(func.count()).select_from(Category))).scalar()
        if seed_categories and category_count == 0:
            for name, kind, account_code in BASE_CATEGORIES:
                db.add(Category(name=name, kind=kind, account_code=account_code))

        # Number series
        series_count = (await db.execute(select(func.count()).select_from(NumberSeries))).scalar()
        if series_count == 0:
            db.add(NumberSeries(doc_type=SeriesDocType.invoice, format="%YYYY%-%NNNN%",
                                year_reset=True, is_default=True))
            db.add(NumberSeries(doc_type=SeriesDocType.credit_note, prefix="R-",
                                format="%YYYY%-%NNNN%", year_reset=True, is_default=True))
            db.add(NumberSeries(doc_type=SeriesDocType.purchase, prefix="PUR",
                                format="%NNNNN%", year_reset=False, is_default=True))
            db.add(NumberSeries(doc_type=SeriesDocType.quote, prefix="P-",
                                format="%YYYY%-%NNNN%", year_reset=True, is_default=True))

        # Payment methods
        method_count = (await db.execute(
            select(func.count()).select_from(PaymentMethod)
        )).scalar()
        if method_count == 0:
            for name, kind, is_default in DEFAULT_PAYMENT_METHODS:
                db.add(PaymentMethod(name=name, kind=kind, is_default=is_default))

        # Import profiles
        profile_count = (await db.execute(select(func.count()).select_from(ImportProfile))).scalar()
        if profile_count == 0:
            for profile in BUILTIN_PROFILES:
                db.add(ImportProfile(**profile, is_builtin_seed=True))

        # Chart of accounts — idempotent per code so new seed accounts land
        # on existing installations too
        existing_codes = set(
            (await db.execute(select(ChartAccount.code))).scalars().all()
        )
        for code, name, kind in CHART_OF_ACCOUNTS:
            if code not in existing_codes:
                db.add(ChartAccount(code=code, name=name, kind=kind))

        # Feature flags (composite PK: organization + key)
        from app.db.tenancy import require_current_org

        for key in DEFAULT_FLAGS:
            if await db.get(FeatureFlag, (require_current_org(), key)) is None:
                db.add(FeatureFlag(key=key, enabled=True))


async def _seed_personal(db, *, seed_categories: bool = True) -> None:
    """Personal organizations: spending categories, card-first payment
    methods and import profiles — no taxes, series or chart of accounts."""
    from app.db.models.paymethods import PaymentMethod, PaymentMethodKind

    category_count = (await db.execute(select(func.count()).select_from(Category))).scalar()
    if seed_categories and category_count == 0:
        for name, kind_, account_code in PERSONAL_CATEGORIES:
            db.add(Category(name=name, kind=kind_, account_code=account_code))

    profile_count = (await db.execute(select(func.count()).select_from(ImportProfile))).scalar()
    if profile_count == 0:
        for profile in BUILTIN_PROFILES:
            db.add(ImportProfile(**profile, is_builtin_seed=True))

    method_count = (await db.execute(select(func.count()).select_from(PaymentMethod))).scalar()
    if method_count == 0:
        db.add(PaymentMethod(name="Tarjeta", kind=PaymentMethodKind.card, is_default=True))
        db.add(PaymentMethod(name="Transferencia bancaria", kind=PaymentMethodKind.transfer))
        db.add(PaymentMethod(name="Efectivo", kind=PaymentMethodKind.cash))
        db.add(PaymentMethod(name="Bizum", kind=PaymentMethodKind.other))

    from app.db.tenancy import require_current_org

    for key in DEFAULT_FLAGS:
        if await db.get(FeatureFlag, (require_current_org(), key)) is None:
            db.add(FeatureFlag(key=key, enabled=True))
