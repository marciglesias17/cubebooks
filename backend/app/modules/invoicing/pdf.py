"""Invoice PDF rendering: Jinja2 template (stored in DB, panel-editable) →
WeasyPrint. WeasyPrint is imported lazily because it needs system libraries
(pango/cairo); in their absence the API returns a clear error instead of
failing to boot.

Template context: invoice, contact, company, css, logo_src (data URI or None).
The company logo is embedded as a base64 data URI so WeasyPrint needs no
network/auth access to fetch it.
"""

import base64
from types import SimpleNamespace

from jinja2 import BaseLoader
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidStateError
from app.core.settings_service import CompanySettings, get_setting
from app.core.storage import read_bytes
from app.db.models.contacts import Contact
from app.db.models.documents import Document
from app.db.models.invoicing import Invoice
from app.db.models.paymethods import PaymentMethod
from app.db.models.settings import PdfTemplate

# Templates are panel-editable by org admins, i.e. untrusted input. A sandboxed
# environment blocks attribute traversal to Python internals (e.g.
# {{ cycler.__init__.__globals__ }}) that would otherwise be SSTI -> RCE.
_env = SandboxedEnvironment(loader=BaseLoader(), autoescape=True)

DEFAULT_TEMPLATE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>{{ css }}</style></head>
<body>
  <div class="accent-bar"></div>
  <header>
    <div class="header-row">
      <div class="brand">
        {% if logo_src %}<img class="logo" src="{{ logo_src }}" alt="logo">{% endif %}
        <div class="issuer">
          <strong>{{ company.legal_name }}</strong><br>
          {{ company.tax_id }}<br>{{ company.address }}
          {% if company.email %}<br>{{ company.email }}{% endif %}
          {% if company.phone %}<br>{{ company.phone }}{% endif %}
        </div>
      </div>
      <div class="doc-meta">
        <h1>{{ {'credit_note': 'ABONO', 'quote': 'PRESUPUESTO'}.get(invoice.kind.value, 'FACTURA') }}</h1>
        <div class="number">{{ invoice.full_number }}</div>
        <table class="meta-table">
          <tr><td>Fecha</td><td>{{ invoice.issue_date }}</td></tr>
          <tr><td>{{ 'Válido hasta' if invoice.kind.value == 'quote' else 'Vencimiento' }}</td>
              <td>{{ invoice.due_date or '—' }}</td></tr>
        </table>
      </div>
    </div>
    <div class="customer">
      {% set cmap = {
        'AD':'Andorra','ES':'España','FR':'Francia','PT':'Portugal','US':'Estados Unidos',
        'GB':'Reino Unido','DE':'Alemania','IT':'Italia','BR':'Brasil','MX':'México',
        'AR':'Argentina','CO':'Colombia','CL':'Chile','PE':'Perú','UY':'Uruguay','VE':'Venezuela',
        'BE':'Bélgica','NL':'Países Bajos','CH':'Suiza','LU':'Luxemburgo','IE':'Irlanda',
        'AT':'Austria','SE':'Suecia','NO':'Noruega','DK':'Dinamarca','FI':'Finlandia',
        'PL':'Polonia','CA':'Canadá','MA':'Marruecos','JP':'Japón','CN':'China'
      } %}
      <div class="label">{{ 'Presupuesto para' if invoice.kind.value == 'quote' else 'Facturar a' }}</div>
      <strong>{{ contact.legal_name }}</strong>{% if contact.trade_name
      %} · {{ contact.trade_name }}{% endif %}<br>
      {% if contact.tax_id %}<span class="muted">NRT</span> {{ contact.tax_id }}<br>{% endif %}
      {% if contact.vat_number %}<span class="muted">VAT</span> {{ contact.vat_number }}<br>{% endif %}
      {% if contact.address %}{{ contact.address }}<br>{% endif %}
      {% if contact.city or contact.postal_code or contact.province
      %}{{ contact.city or '' }}{% if contact.province
      %}, {{ contact.province }}{% endif %}{% if contact.postal_code
      %} {{ contact.postal_code }}{% endif %}<br>{% endif %}
      {% if contact.country %}{{ cmap.get(contact.country, contact.country) }}<br>{% endif %}
      {% if contact.phone %}<span class="contact-line">{{ contact.phone }}</span>{% endif %}
    </div>
  </header>
  <table class="lines">
    <thead><tr><th>Descripción</th><th class="num">Cant.</th><th class="num">Precio</th>
      <th class="num">Imp. %</th><th class="num">Importe</th></tr></thead>
    <tbody>
    {% for line in invoice.lines %}
      <tr>
        <td class="desc">{{ line.description }}</td>
        <td class="num">{{ line.qty }}</td>
        <td class="num">{{ line.unit_price }}</td>
        <td class="num">{{ line.tax_rate_snapshot }}</td>
        <td class="num">{{ line.line_subtotal }} {{ invoice.currency }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  <section class="totals">
    <table>
      <tr><td>Base imponible</td><td class="num">{{ invoice.subtotal }} {{ invoice.currency }}</td></tr>
      <tr><td>IGI</td><td class="num">{{ invoice.tax_total }} {{ invoice.currency }}</td></tr>
      <tr class="grand"><td>TOTAL</td><td class="num">{{ invoice.total }} {{ invoice.currency }}</td></tr>
    </table>
  </section>
  <section class="extra">
    {% if invoice.payment_method
    %}<div><span class="label">Método de pago</span> {{ invoice.payment_method }}</div>{% endif %}
    {% if payment_instructions
    %}<div><span class="label">Datos de pago</span> <span class="pay-body">{{ payment_instructions
    }}</span></div>{% endif %}
    {% if invoice.notes %}<div><span class="label">Observaciones</span> {{ invoice.notes }}</div>{% endif %}
  </section>
  <footer>{{ company.invoice_footer }}</footer>
</body></html>"""

DEFAULT_TEMPLATE_CSS = """
@page { size: A4; margin: 0 0 24mm 0; }
body { font-family: Helvetica, Arial, sans-serif; font-size: 10.5px; color: #24292f;
  margin: 0; padding: 0 18mm; }
.accent-bar { height: 7px; background: {{ company.pdf_accent_color }}; margin: 0 -18mm 26px; }
.header-row { display: flex; justify-content: space-between; align-items: flex-start; }
.logo { max-height: 58px; max-width: 210px; margin-bottom: 12px; }
h1 { font-size: 21px; margin: 0; color: {{ company.pdf_accent_color }};
  letter-spacing: .04em; text-align: right; }
.number { font-size: 13px; font-weight: bold; text-align: right; color: #444; margin: 3px 0 10px; }
.meta-table { margin-left: auto; }
.meta-table td { padding: 2px 0 2px 16px; text-align: right; color: #555; }
.meta-table td:first-child { font-size: 8.5px; text-transform: uppercase;
  letter-spacing: .06em; color: #999; }
.issuer { line-height: 1.55; color: #444; }
.issuer strong { color: #111; font-size: 12px; }
.customer { margin: 24px 0 4px; padding: 12px 14px; background: #f6f7f9;
  border-left: 3px solid {{ company.pdf_accent_color }}; border-radius: 4px;
  line-height: 1.55; width: 46%; }
.customer .label { font-size: 8.5px; text-transform: uppercase; letter-spacing: .07em;
  color: #8a8f98; margin-bottom: 3px; }
.customer .muted { font-size: 8.5px; text-transform: uppercase; letter-spacing: .05em;
  color: #8a8f98; margin-right: 4px; }
.customer .contact-line { color: #6b7280; }
table.lines { width: 100%; border-collapse: collapse; margin-top: 18px; }
table.lines th { text-align: left; font-size: 8.5px; text-transform: uppercase;
  letter-spacing: .07em; color: #fff; background: {{ company.pdf_accent_color }};
  padding: 7px 8px; }
table.lines th.num { text-align: right; }
table.lines td { padding: 8px; border-bottom: 1px solid #eceef1; vertical-align: top; }
table.lines tr:nth-child(even) td { background: #fafbfc; }
td.desc { white-space: pre-line; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.totals { margin-top: 16px; display: flex; justify-content: flex-end; }
.totals table { border-collapse: collapse; min-width: 46%; }
.totals td { padding: 5px 8px; color: #444; }
.totals .grand td { font-size: 14px; font-weight: bold; color: #fff;
  background: {{ company.pdf_accent_color }}; }
.extra { margin-top: 22px; line-height: 1.7; color: #444; }
.extra .label { font-size: 8.5px; text-transform: uppercase; letter-spacing: .07em;
  color: #8a8f98; margin-right: 8px; }
/* Bank details keep the line breaks typed into the payment method. */
.extra .pay-body { white-space: pre-line; }
footer { margin-top: 34px; font-size: 8.5px; color: #8a8f98;
  border-top: 1px solid #eceef1; padding-top: 10px; line-height: 1.6; }
"""


async def get_active_template(db: AsyncSession) -> tuple[str, str, int]:
    """Return (html, css, version) of the default active template, or built-ins."""
    stmt = select(PdfTemplate).where(PdfTemplate.active.is_(True)).order_by(
        PdfTemplate.is_default.desc(), PdfTemplate.created_at
    )
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return DEFAULT_TEMPLATE_HTML, DEFAULT_TEMPLATE_CSS, 0
    return row.html, row.css, row.version


async def get_logo_data_uri(db: AsyncSession, company: CompanySettings) -> str | None:
    """Company logo as an embeddable data URI (WeasyPrint-friendly)."""
    if not company.logo_document_id:
        return None
    doc = await db.get(Document, company.logo_document_id)
    if doc is None:
        return None
    data = read_bytes(doc.storage_path)
    return f"data:{doc.mime};base64,{base64.standard_b64encode(data).decode()}"


def _safe_url_fetcher(url: str):
    """Only allow embedded data: URIs (logo). Blocks http(s)/file/… so a
    malicious template can't SSRF or read local files via <img src=…>."""
    if not url.startswith("data:"):
        raise ValueError(f"Blocked external resource in PDF template: {url[:40]}")
    from weasyprint import default_url_fetcher

    return default_url_fetcher(url)


def _render(html_src: str, css_src: str, context: dict) -> bytes:
    try:
        from weasyprint import HTML
    except Exception as exc:  # missing system libs (pango/cairo)
        raise InvalidStateError(
            "PDF engine unavailable: WeasyPrint system libraries not installed"
        ) from exc
    # CSS goes through Jinja too, so templates can use e.g.
    # {{ company.pdf_accent_color }} inside style rules. Template errors
    # (including sandbox SecurityError on a malicious template) surface as a
    # clean 422 instead of a 500 with a traceback.
    from jinja2 import TemplateError

    try:
        css = _env.from_string(css_src).render(**context)
        html = _env.from_string(html_src).render(css=css, **context)
    except TemplateError as exc:
        raise InvalidStateError("Invalid PDF template") from exc
    return HTML(string=html, url_fetcher=_safe_url_fetcher).write_pdf()


async def _payment_instructions(db: AsyncSession, invoice: Invoice) -> str | None:
    """Bank details / notes attached to the invoice's payment method, printed in
    the 'Datos de pago' block. Invoices store the method name as free text, so
    the catalog row is matched by name (unique per organization)."""
    if not invoice.payment_method:
        return None
    stmt = select(PaymentMethod.instructions).where(
        PaymentMethod.name == invoice.payment_method
    )
    return (await db.execute(stmt)).scalars().first()


async def render_invoice_pdf(db: AsyncSession, invoice: Invoice, contact: Contact) -> tuple[bytes, int]:
    """Render the invoice to PDF bytes. Returns (pdf_bytes, template_version)."""
    company: CompanySettings = await get_setting(db, "company")
    html_src, css_src, version = await get_active_template(db)
    logo_src = await get_logo_data_uri(db, company)
    # The method's own instructions win; otherwise fall back to the company-wide
    # bank details so the "Datos de pago" block shows on every invoice.
    payment_instructions = await _payment_instructions(db, invoice) or company.bank_details or None
    pdf = _render(html_src, css_src, {
        "invoice": invoice, "contact": contact, "company": company, "logo_src": logo_src,
        "payment_instructions": payment_instructions,
    })
    return pdf, version


async def persist_pdf_document(db: AsyncSession, pdf_bytes: bytes, filename: str) -> Document:
    """Store a rendered PDF as a content-addressed Document, reusing an existing
    row when the same bytes are already stored in this organization. Two
    documents can render byte-identically (common with migrated data — many
    invoices share the same single line and amount), which would otherwise
    violate the (organization_id, sha256) unique constraint and 500."""
    from app.core.storage import sha256_hex, store_bytes

    sha = sha256_hex(pdf_bytes)
    existing = (
        await db.execute(select(Document).where(Document.sha256 == sha))
    ).scalars().first()
    if existing is not None:
        return existing
    _, path = store_bytes(pdf_bytes, suffix=".pdf")
    doc = Document(
        sha256=sha, storage_path=path, mime="application/pdf",
        size=len(pdf_bytes), original_filename=filename,
    )
    db.add(doc)
    await db.flush()
    return doc


def _sample_context() -> dict:
    """Fake invoice/contact used by the template preview in the panel."""
    lines = [
        SimpleNamespace(description="Gestión de infraestructura — mensual", qty="1",
                        unit_price="1450.00", tax_rate_snapshot="4.5",
                        line_subtotal="1450.00", line_tax="65.25", line_total="1515.25"),
        SimpleNamespace(description="Soporte 24/7 (horas)", qty="10",
                        unit_price="35.00", tax_rate_snapshot="4.5",
                        line_subtotal="350.00", line_tax="15.75", line_total="365.75"),
    ]
    invoice = SimpleNamespace(
        kind=SimpleNamespace(value="invoice"), full_number="2026-0042",
        issue_date="2026-07-02", due_date="2026-08-01", currency="EUR",
        subtotal="1800.00", tax_total="81.00", total="1881.00",
        payment_method="Transferencia", lines=lines,
    )
    contact = SimpleNamespace(
        legal_name="Cliente de Ejemplo SL", trade_name="EJEMPLO",
        tax_id="L-123456-Z", vat_number=None,
        address="Carrer de l'Exemple 1", city="Andorra la Vella", postal_code="AD500",
        province=None, country="AD",
        email="info@ejemplo.ad", phone="+376 800 800",
    )
    return {
        "invoice": invoice, "contact": contact,
        "payment_instructions": "IBAN AD12 0001 2030 2003 5910 0100\nBIC / SWIFT: CRDAADADXXX",
    }


async def render_preview_pdf(db: AsyncSession, html_src: str, css_src: str) -> bytes:
    """Render a template draft against sample data (panel preview)."""
    company: CompanySettings = await get_setting(db, "company")
    logo_src = await get_logo_data_uri(db, company)
    context = _sample_context()
    context.update({"company": company, "logo_src": logo_src})
    return _render(html_src or DEFAULT_TEMPLATE_HTML, css_src or DEFAULT_TEMPLATE_CSS, context)
