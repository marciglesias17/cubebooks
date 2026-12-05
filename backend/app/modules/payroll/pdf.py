"""Payslip PDF rendering: hardcoded Jinja2 template → WeasyPrint.

WeasyPrint is imported lazily (same approach as invoicing/pdf.py) because it
needs system libraries (pango/cairo); in their absence the API returns a clear
error instead of failing to boot. Rendering works inside the Docker image
where those libraries are installed.

The company logo is embedded as a base64 data URI (reused from the invoicing
renderer) so WeasyPrint needs no network/auth access to fetch it.
"""

from jinja2 import BaseLoader, Environment
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidStateError
from app.core.settings_service import CompanySettings, get_setting
from app.db.models.payroll import Employee, PayrollRun, Payslip
from app.modules.invoicing.pdf import get_logo_data_uri

_env = Environment(loader=BaseLoader(), autoescape=True)

MONTHS_ES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)

PAYSLIP_TEMPLATE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>{{ css }}</style></head>
<body>
  <header>
    <div class="header-row">
      <div>
        {% if logo_src %}<img class="logo" src="{{ logo_src }}" alt="logo">{% endif %}
        <div class="issuer">
          <strong>{{ company.legal_name }}</strong><br>
          {{ company.tax_id }}<br>{{ company.address }}
        </div>
      </div>
      <div class="doc-meta">
        <h1>NÓMINA</h1>
        <div class="period">{{ period }}</div>
      </div>
    </div>
    <div class="employee">
      <div class="label">Empleado</div>
      <strong>{{ employee.name }}</strong><br>
      {% if employee.position %}{{ employee.position }}<br>{% endif %}
      NRT: {{ employee.tax_id or '—' }} · CASS: {{ employee.cass_number or '—' }}<br>
      {% if employee.iban %}IBAN: {{ employee.iban }}{% endif %}
    </div>
  </header>
  <table class="amounts">
    <thead><tr><th>Concepto</th><th class="num">Importe</th></tr></thead>
    <tbody>
      <tr><td>Salario bruto</td><td class="num">{{ payslip.gross }} EUR</td></tr>
      <tr><td>Retención IRPF</td><td class="num">-{{ payslip.irpf_amount }} EUR</td></tr>
      <tr><td>Cotización CASS (trabajador)</td>
        <td class="num">-{{ payslip.cass_employee }} EUR</td></tr>
      <tr class="grand"><td>Neto a percibir</td><td class="num">{{ payslip.net }} EUR</td></tr>
    </tbody>
  </table>
  <section class="employer">
    <div class="label">Coste de empresa (informativo)</div>
    <table>
      <tr><td>Cotización CASS (empresa)</td><td class="num">{{ payslip.cass_employer }} EUR</td></tr>
      <tr><td>Coste total empresa</td><td class="num">{{ employer_cost }} EUR</td></tr>
    </table>
  </section>
  {% if payslip.notes %}<section class="notes">{{ payslip.notes }}</section>{% endif %}
  <footer>{{ company.legal_name }} · {{ company.tax_id }}</footer>
</body></html>"""

PAYSLIP_TEMPLATE_CSS = """
@page { size: A4; margin: 22mm 18mm; }
body { font-family: Helvetica, Arial, sans-serif; font-size: 10.5px; color: #1a1a1a; }
.header-row { display: flex; justify-content: space-between; }
.logo { max-height: 52px; max-width: 200px; margin-bottom: 10px; }
h1 { font-size: 20px; margin: 0; color: #111; text-align: right; }
.period { font-size: 13px; text-align: right; color: #444; margin-bottom: 8px; }
.issuer { line-height: 1.5; }
.employee { margin: 22px 0 6px; padding: 10px 12px; background: #f5f5f7; border-radius: 6px;
  line-height: 1.5; width: 55%; }
.label { font-size: 8.5px; text-transform: uppercase; letter-spacing: .06em; color: #888; }
table.amounts { width: 100%; border-collapse: collapse; margin-top: 14px; }
table.amounts th { text-align: left; font-size: 9px; text-transform: uppercase;
  letter-spacing: .05em; color: #666; border-bottom: 1.5px solid #222; padding: 6px 4px; }
table.amounts td { padding: 7px 4px; border-bottom: 1px solid #e8e8e8; }
table.amounts .grand td { font-size: 13px; font-weight: bold; border-top: 1.5px solid #222; }
.num { text-align: right; }
.employer { margin-top: 18px; color: #444; }
.employer table { border-collapse: collapse; min-width: 45%; }
.employer td { padding: 4px 6px 4px 0; }
.notes { margin-top: 18px; color: #444; }
footer { margin-top: 36px; font-size: 8.5px; color: #777; border-top: 1px solid #eee;
  padding-top: 8px; }
"""


def _render(html_src: str, css_src: str, context: dict) -> bytes:
    try:
        from weasyprint import HTML
    except Exception as exc:  # missing system libs (pango/cairo)
        raise InvalidStateError(
            "PDF engine unavailable: WeasyPrint system libraries not installed"
        ) from exc
    html = _env.from_string(html_src).render(css=css_src, **context)
    return HTML(string=html).write_pdf()


async def render_payslip_pdf(
    db: AsyncSession, run: PayrollRun, employee: Employee, payslip: Payslip
) -> bytes:
    """Render a payslip to PDF bytes using the company panel settings."""
    company: CompanySettings = await get_setting(db, "company")
    logo_src = await get_logo_data_uri(db, company)
    period = f"{MONTHS_ES[run.month - 1].capitalize()} {run.year}"
    return _render(PAYSLIP_TEMPLATE_HTML, PAYSLIP_TEMPLATE_CSS, {
        "company": company,
        "employee": employee,
        "payslip": payslip,
        "run": run,
        "period": period,
        "employer_cost": (payslip.gross or 0) + (payslip.cass_employer or 0),
        "logo_src": logo_src,
    })
