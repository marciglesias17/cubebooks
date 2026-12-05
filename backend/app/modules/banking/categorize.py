"""Hybrid auto-categorization of bank movements.

Two passes, cheapest first:
1. A built-in merchant dictionary + the normalized counterparty (free, offline,
   deterministic). Covers the long tail of recurring merchants — subscriptions,
   supermarkets, fuel, delivery, insurers — with an Andorran/Spanish/Catalan
   slant to match the local banks.
2. Claude for whatever the dictionary does not recognize, in batches, choosing
   only from the organization's own category names.

Category names below are the canonical Spanish labels seeded for personal
organizations; they are resolved to the active org's Category rows by name, so a
rule that names a category the org does not have is simply skipped.
"""

import json
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Ordered most-specific first: the first keyword found in the haystack wins, so
# brand subscriptions must precede broad merchant families.
_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Telefonía e internet", (
        "andorra telecom", "andorratelecom", "movistar", "vodafone", "orange",
        " som ", "digi mobil", "masmovil", "yoigo", "pepephone", "lowi", " o2 ",
    )),
    ("Suscripciones", (
        "netflix", "spotify", "hbo", "disney", "prime video", "amazon prime",
        "youtube", "apple.com/bill", "itunes", "icloud", "google workspace",
        "google storage", "google one", "microsoft", "office 365", "openai",
        "chatgpt", "anthropic", "claude.ai", "adobe", "dropbox", "github",
        "notion", "patreon", "twitch", "canva", "linkedin", "aws ", "amazon web",
        # Fallback for organizations without "Telefonía e internet"
        "andorra telecom", "movistar", "vodafone", "orange", " som ",
        "andorratelecom",
    )),
    ("Seguridad social", (
        " cass ", "c.a.s.s", "cotit", "seguridad social", "seguretat social",
    )),
    ("Impuestos y tasas", (
        "govern andorra", "govern d'andorra", "comu d", "hacienda",
        "agencia tributaria", "aeat", "tributs", "impost", "impuesto", "multa",
        "sancio", " taxa ", " tasa ",
    )),
    ("Comisiones bancarias", (
        "comision", "comissio", "gastos de admin", "desp.d'admcio",
        "manteniment compte", "mantenimiento cuenta", "cuota tarjeta",
        "quota targeta", "wise charges",
    )),
    ("Efectivo", (
        "caixer", "cajero", " atm ", "retirada efectiu", "retirada efectivo",
        "reintegro", "disposicio efectiu", "cash withdrawal",
    )),
    ("Salud", (
        "farmacia", "farmacie", "pharmacy", "clinica", "clínica", "dental",
        "dentista", "hospital", "dkv", "sanitas", "adeslas", "asisa",
        "optica", "óptica", "fisio", "psicolog", "medic", "hospitalari",
    )),
    ("Mascotas", (
        "veterinar", "kiwoko", "tiendanimal", "zooplus", "mascota", "mascotes",
    )),
    ("Tabaco", ("estanc ", "estanco", "tabac", "tobacco")),
    ("Supermercado", (
        "mercadona", "carrefour", "lidl", "aldi", "dia ", "condis", "bonpreu",
        "esclat", "caprabo", "consum", "alcampo", "eroski", "spar",
        "supermercat", "supermercado", "grocery", "clarel", "mercat", "e.leclerc",
        "leclerc", "andorra 2000", "hiper",
    )),
    ("Restaurantes", (
        "restaurant", "restaurante", "cafeteria", "cafè", "cafe ", "mcdonald",
        "burger", "kfc", "telepizza", "domino", "pizza", "glovo", "uber eats",
        "just eat", "justeat", "deliveroo", "starbucks",
        "sushi", "kebab", "tapas", "braseria", "pastisseria", "fleca", "bar ",
    )),
    ("Gasolina", (
        "gasolin", "carburant", "benzina", "repsol", "cepsa", "moeve", "meroil",
        "galp", "shell", "petrol", " bp ", "eess", " area ", "estacio servei",
    )),
    ("Parkings", (
        "parking", "aparcament", "aparcamiento", " saba ", "zona blava",
        "zona azul", "parquimetre", "parquimetro",
    )),
    ("Taller", (
        "taller", "pneumatic", "neumatic", "norauto", "midas", "feu vert",
        " itv ", "recanvis", "recambios",
    )),
    ("Vehículo", (
        "autopista", "peaje", "peatge", "rentat de cotxe", "lavado",
        "autoescuela", "autoescola", "auto escola", "auto escuela",
        # Fallback for organizations without Gasolina / Parkings / Taller
        "gasolin", "carburant", "benzina", "repsol", "cepsa", "moeve", "meroil",
        "galp", "shell", "petrol", " bp ", "eess", " area ", "estacio servei",
        "parking", "aparcament", " itv ", "taller", "pneumatic", "neumatic",
        "norauto", "midas", "feu vert",
    )),
    ("Transporte", (
        "uber", "cabify", "bolt", "taxi", "renfe", "fgc", "metro", " tmb ",
        "autobus", " bus ", "carsharing", "avis", "hertz", "europcar",
        # Fallback for organizations without "Vehículo"
        "gasolin", "carburant", "benzina", "repsol", "cepsa", "galp", "shell",
        "petrol", "parking", "aparcament", "autopista", "peaje", "eess",
        " area ", "estacio servei",
    )),
    ("Viajes", (
        "booking", "airbnb", "hotel", "hostel", "ryanair", "vueling", "iberia",
        "easyjet", "air europa", "expedia", "kayak", "trivago", "edreams",
        "trainline", "airport", "aeroport", "lufthansa",
    )),
    ("Deporte", (
        "gym", "gimnas", "complex esportiu", "esport", "decathlon", "padel",
        "golf", "crossfit", "fitness", "piscina",
    )),
    ("Ocio", (
        "cinema", "cinesa", "yelmo", "grandvalira", "caldea", "spa ", "gym",
        "gimnas", "complex esportiu", "esport", "decathlon", "steam",
        "playstation", "nintendo", "xbox", "museo", "museu", "teatre", "teatro",
        "padel", "golf", "netflix games", "ticketmaster", "concert",
    )),
    ("Vivienda", (
        "lloguer", "alquiler", "hipoteca", "mortgage", "electricitat",
        "endesa", "iberdrola", "naturgy", "aigua", "immobiliari", "immobiliaria",
        "comunidad", "comunitat", "seguro hogar", "llar",
    )),
    ("Seguros", (
        "seguro", "assegur", "insurance", " axa ",
        "allianz", "mapfre", "zurich", "generali", "mutua", "polissa", "poliza",
    )),
    # Fallback for organizations without "Seguros"
    ("Salud", ("assegurances", "asseguranca")),
    ("Hogar", (
        "ikea", "leroy merlin", "bricolatge", "bricolaje", "ferreteria", "jysk",
        "conforama", "zara home", "maisons du monde", "mobles", "muebles",
    )),
    ("Tecnología", (
        "apple store", "mediamarkt", "media markt", "fnac", "pccomponentes",
        "electronica", "informatica", "xiaomi", "samsung",
    )),
    ("Ropa y calzado", (
        "zara", "h&m", " mango ", "pull&bear", "pull and bear", "bershka",
        "stradivarius", "massimo dutti", "primark", "shein", "nike", "adidas",
        "uniqlo", "zalando", "sabateria", "zapateria", "calzado",
    )),
    ("Cuidado personal", (
        "perruqueria", "peluqueria", "barber", "estetica", "sephora", "druni",
        "primor", "perfumeria",
    )),
    ("Educación", (
        "universitat", "universidad", "escola", "colegio", "academia", "udemy",
        "coursera", "llibreria", "libreria", "matricula",
    )),
    ("Donaciones", (
        "donacio", "donacion", "donativ", "unicef", "creu roja", "cruz roja",
        "caritas", "medicos sin fronteras", "gofundme",
    )),
    ("Inversiones", (
        "degiro", "interactive brokers", "trade republic", "etoro", "binance",
        "coinbase", "kraken", "indexa", "myinvestor", "pla de pensions",
        "plan de pensiones",
    )),
    ("Compras", (
        "amazon", "aliexpress", "ebay", "temu",
        "wallapop", "vinted",
    )),
    # Income
    ("Nómina", ("nomina", "nòmina", "salario", "salari", "payroll", "salary")),
    ("Reembolsos", ("reembols", "devolucion", "devolucio", "refund")),
    ("Intereses y dividendos", ("interes", "int. credit", "int credit", "dividend")),
    ("Otros ingresos", ("interes", "int. credit", "int credit", "dividend",
                        "reembols", "devolucion", "devolució", "refund")),
]


def _norm(text: str | None) -> str:
    if not text:
        return ""
    stripped = "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )
    return stripped.lower()


def dictionary_category_names() -> set[str]:
    """Lowercased category names the built-in merchant dictionary can assign.
    Compared exactly as `rule_category` does (case-insensitive, accent-sensitive),
    so a category outside this set is never auto-assigned by the dictionary."""
    return {name.lower() for name, _ in _RULES}


def normalize_pattern(text: str) -> str:
    """Canonical stored form of a learned-rule pattern (lowercase, accents
    stripped, trimmed, capped to the column length). Single source of truth for
    create/preview/update so a rule always previews as it will be stored."""
    return _norm(text).strip()[:120]


def pattern_matches(pattern: str, counterparty: str | None, description: str | None) -> bool:
    """Whether a learned rule's pattern appears in a movement. Each field is
    matched separately so a multi-word pattern cannot straddle the boundary
    between the end of the counterparty and the start of the description."""
    return (
        pattern in f" {_norm(counterparty)} "
        or pattern in f" {_norm(description)} "
    )


def rule_category(
    counterparty: str | None,
    description: str | None,
    available: set[str] | None = None,
) -> str | None:
    """Canonical category name for a movement from the merchant dictionary, or
    None when nothing matches (left for the AI pass).

    `available` holds the lowercase category names the movement may take; rules
    for any other category are skipped, so a specific category the organization
    lacks (e.g. "Vehículo") falls through to the broader one that also lists the
    keyword ("Transporte")."""
    haystack = f" {_norm(counterparty)} {_norm(description)} "
    for category, keywords in _RULES:
        if available is not None and category.lower() not in available:
            continue
        if any(kw in haystack for kw in keywords):
            return category
    return None


_SYSTEM = """You categorize bank movements for a personal/business finance app.
You are given a numbered list of movements (date, amount in EUR — negative is
money out — merchant/counterparty and description) and a fixed list of allowed
categories. Assign each movement the single best category from the allowed list.
Rules:
- Use ONLY the allowed category names, copied exactly.
- If none fits, use null.
- Positive amounts are income; pick an income category when one applies.
- Descriptions may be in Spanish, Catalan or English.
Return ONLY a JSON object mapping the movement number (as a string) to the chosen
category name or null. No prose, no code fences."""


async def ai_categorize(
    db: AsyncSession,
    items: list[dict],
    categories: list[str],
) -> dict[int, str]:
    """Ask Claude to categorize a batch. items: [{"i", "date", "amount",
    "counterparty", "description"}]. Returns {index -> category name} for the
    entries the model could place. Records the spend as an AI job."""
    from decimal import Decimal

    from app.core.settings_service import AISettings, get_setting
    from app.db.base import utcnow
    from app.db.models.ai import AIJob, AIJobKind, AIJobStatus
    from app.modules.ai.extractor import _estimate_cost, _get_client

    settings: AISettings = await get_setting(db, "ai")
    job = AIJob(kind=AIJobKind.classify, input_ref=f"categorize:{len(items)}",
                model=settings.model, status=AIJobStatus.running)
    db.add(job)
    await db.flush()
    try:
        lines = [
            f'{it["i"]}. {it["date"]} | {it["amount"]} € | '
            f'{(it["counterparty"] or "").strip()} | {(it["description"] or "").strip()}'
            for it in items
        ]
        user = (
            "Allowed categories: " + ", ".join(categories) + "\n\nMovements:\n"
            + "\n".join(lines)
        )
        client = _get_client()
        response = await client.messages.create(
            model=settings.model,
            max_tokens=4000,
            system=_SYSTEM,
            messages=[{"role": "user", "content": user}],
        )
        text = next(b.text for b in response.content if b.type == "text")
        start, end = text.find("{"), text.rfind("}")
        raw = json.loads(text[start : end + 1]) if start != -1 and end != -1 else {}
        allowed = {c.lower(): c for c in categories}
        result: dict[int, str] = {}
        for key, value in raw.items():
            if value and str(value).lower() in allowed:
                try:
                    result[int(key)] = allowed[str(value).lower()]
                except (ValueError, TypeError):
                    continue
        job.status = AIJobStatus.done
        job.tokens_in = response.usage.input_tokens
        job.tokens_out = response.usage.output_tokens
        job.cost_estimate = Decimal(
            str(round(_estimate_cost(settings.model, job.tokens_in, job.tokens_out), 6))
        )
        job.result = {"categorized": len(result)}
        job.finished_at = utcnow()
        return result
    except Exception as exc:
        job.status = AIJobStatus.failed
        job.error = str(exc)
        job.finished_at = utcnow()
        raise


@dataclass
class AutoCategorizeResult:
    """Counts for one categorization pass. `remaining` is what is still
    uncategorized after it — the caller repeats while it is > 0."""

    org_rules: int = 0
    rules: int = 0
    ai: int = 0
    remaining: int = 0
    ai_error: str | None = None


async def _live_category_ids(db: AsyncSession, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The ids among `ids` whose category still exists right now.

    Categories can be deleted or merged from the panel while a pass is running
    (the worker keeps its transaction open across the AI calls). The read locks
    the rows on purpose: on MySQL a locking read sees what is committed now
    rather than this transaction's snapshot, and the shared lock makes a later
    delete wait for our commit instead of pulling the row from under the
    assignment. By primary key only, so no range is locked and new categories
    can still be created meanwhile."""
    from app.db.models.catalog import Category

    if not ids:
        return set()
    rows = await db.execute(
        select(Category.id).where(Category.id.in_(ids)).with_for_update(read=True)
    )
    return set(rows.scalars().all())


async def run_auto_categorize(
    db: AsyncSession,
    account_id: uuid.UUID | None = None,
    use_ai: bool = True,
    ai_limit: int = 300,
) -> AutoCategorizeResult:
    """Categorize the uncategorized movements of the active organization: the
    free merchant dictionary first, then Claude for the remainder (capped at
    `ai_limit` per pass). AI failures (no key / budget exhausted) are captured in
    `ai_error` so the rule matches still stand.

    Flushes but does not commit — the caller owns the transaction, so the API
    endpoint and the post-import worker job can each add their own audit row."""
    from app.db.models.banking import BankTransaction, CategoryRule
    from app.db.models.catalog import Category, CategoryKind

    categories = (await db.execute(select(Category))).scalars().all()
    name_to_id = {c.name.lower(): c.id for c in categories}
    # The dictionary cannot tell a refund from a charge by its text, so income
    # categories are only offered to money coming in.
    all_names = set(name_to_id)
    expense_names = {c.name.lower() for c in categories if c.kind != CategoryKind.income}
    category_names = [c.name for c in categories]

    conditions = [
        BankTransaction.deleted_at.is_(None),
        BankTransaction.category_id.is_(None),
    ]
    if account_id is not None:
        conditions.append(BankTransaction.bank_account_id == account_id)
    txs = (await db.execute(
        select(BankTransaction).where(*conditions).order_by(BankTransaction.booking_date.desc())
    )).scalars().all()

    result = AutoCategorizeResult()
    if not txs:
        return result

    # Longest pattern first: when several org rules match the same movement the
    # most specific one wins (mirrors the most-specific-first _RULES ordering).
    org_rules = (await db.execute(
        select(CategoryRule).where(CategoryRule.enabled.is_(True))
    )).scalars().all()
    org_rules.sort(key=lambda r: len(r.pattern), reverse=True)

    remaining: list[BankTransaction] = []
    planned: list[tuple[BankTransaction, uuid.UUID, CategoryRule | None]] = []
    for tx in txs:
        rule = next(
            (r for r in org_rules
             if pattern_matches(r.pattern, tx.counterparty_name, tx.description)),
            None,
        )
        if rule is not None:
            planned.append((tx, rule.category_id, rule))
            continue
        name = rule_category(
            tx.counterparty_name, tx.description,
            all_names if tx.amount > 0 else expense_names,
        )
        category_id = name_to_id.get(name.lower()) if name else None
        if category_id is not None:
            planned.append((tx, category_id, None))
        else:
            remaining.append(tx)
    # A category deleted since the lists above were read is skipped: its
    # movements stay uncategorized for a later pass.
    live = await _live_category_ids(db, {category_id for _, category_id, _ in planned})
    for tx, category_id, rule in planned:
        if category_id not in live:
            continue
        tx.category_id = category_id
        if rule is not None:
            rule.hits += 1
            result.org_rules += 1
        else:
            result.rules += 1
    await db.flush()

    if use_ai and remaining:
        from app.modules.ai.extractor import check_budget

        try:
            await check_budget(db)
            pool = remaining[:ai_limit]
            for start in range(0, len(pool), 40):
                chunk = pool[start : start + 40]
                items = [
                    {"i": i, "date": tx.booking_date.isoformat(), "amount": str(tx.amount),
                     "counterparty": tx.counterparty_name, "description": tx.description}
                    for i, tx in enumerate(chunk)
                ]
                mapping = await ai_categorize(db, items, category_names)
                picks = {
                    i: name_to_id[cat_name.lower()]
                    for i, cat_name in mapping.items()
                    if 0 <= i < len(chunk) and cat_name.lower() in name_to_id
                }
                # The AI call can take long: drop what was deleted meanwhile, or
                # the flush would break the whole transaction on the foreign key
                live = await _live_category_ids(db, set(picks.values()))
                for i, category_id in picks.items():
                    if category_id in live:
                        chunk[i].category_id = category_id
                        result.ai += 1
                await db.flush()
        except Exception as exc:  # noqa: BLE001 — surface any AI failure, keep rule hits
            result.ai_error = str(exc)

    result.remaining = len(txs) - result.org_rules - result.rules - result.ai
    return result
