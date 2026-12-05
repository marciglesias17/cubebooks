"""Audit-trail certificate appended to every completed contract.

The template is a module constant, deliberately NOT a ``PdfTemplate`` row like
the invoice layout. Invoice templates are panel-editable because they are
presentation; this document is evidence, and an organization admin must not be
able to edit the record of who signed what, from where, and when. That is a
security decision, not a convenience one.

Autoescaping is on because the certificate interpolates attacker-influenced
strings verbatim: signer names, user agents, decline reasons.
"""

from datetime import datetime

from jinja2 import BaseLoader, Environment
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidStateError
from app.core.settings_service import CompanySettings, get_setting
from app.db.models.contracts import Contract, ContractEvent, ContractSigner

_env = Environment(loader=BaseLoader(), autoescape=True)

# Spanish labels for the event kinds, so the certificate reads as a narrative
# rather than a dump of enum values.
EVENT_LABELS = {
    "created": "Contrato creado",
    "sent": "Enviado para firma",
    "email_sent": "Correo entregado",
    "email_failed": "Fallo al enviar el correo",
    "viewed": "Documento visualizado",
    "downloaded": "Documento descargado",
    "signed": "Documento firmado",
    "declined": "Firma rechazada",
    "completed": "Proceso completado",
    "certificate_generated": "Certificado generado",
    "expired": "Caducado",
    "voided": "Anulado",
}

CERTIFICATE_HTML = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><style>{{ css }}</style></head><body>
<header>
  {% if logo %}<img class="logo" src="{{ logo }}" alt="">{% endif %}
  <div class="head-text">
    <h1>Certificado de firma electrónica</h1>
    <div class="sub">{{ company.legal_name }}{% if company.tax_id %} · {{ company.tax_id }}{% endif %}</div>
  </div>
</header>

<section>
  <h2>Documento</h2>
  <table class="kv">
    <tr><th>Título</th><td>{{ contract.title }}</td></tr>
    <tr><th>Identificador</th><td class="mono">{{ contract.id }}</td></tr>
    <tr><th>Páginas</th><td>{{ contract.page_count }}</td></tr>
    <tr><th>Enviado</th><td>{{ fmt(contract.sent_at) }}</td></tr>
    <tr><th>Completado</th><td>{{ fmt(contract.completed_at) }}</td></tr>
    <tr><th>SHA-256 del original</th><td class="mono break">{{ contract.original_sha256 or '—' }}</td></tr>
    <tr><th>SHA-256 del documento firmado</th><td class="mono break">{{ body_sha256 or '—' }}</td></tr>
  </table>
  <p class="note">El segundo hash corresponde al documento con las firmas ya estampadas,
  antes de anexar este certificado. El hash del archivo final completo, incluida esta
  página, consta en el expediente del contrato dentro de CubeBooks.</p>
</section>

<section>
  <h2>Firmantes</h2>
  {% for s in signers %}
  <table class="kv signer">
    <tr><th>Nombre</th><td>{{ s.name }}</td></tr>
    <tr><th>Correo electrónico</th><td>{{ s.email }}</td></tr>
    <tr><th>Estado</th><td>{{ signer_status(s) }}</td></tr>
    <tr><th>Fecha de firma</th><td>{{ fmt(s.signed_at) }}</td></tr>
    <tr><th>Método</th><td>{{ signature_method(s) }}</td></tr>
    <tr><th>Dirección IP</th><td class="mono">{{ s.signed_ip or '—' }}</td></tr>
    <tr><th>Navegador</th><td class="small">{{ s.signed_user_agent or '—' }}</td></tr>
    <tr><th>Hash del consentimiento</th><td class="mono break">{{ s.consent_sha256 or '—' }}</td></tr>
  </table>
  {% endfor %}
</section>

<section>
  <h2>Traza de auditoría</h2>
  <table class="events">
    <thead><tr><th>Fecha (UTC)</th><th>Evento</th><th>Actor</th><th>IP</th></tr></thead>
    <tbody>
    {% for e in events %}
      <tr>
        <td class="mono nowrap">{{ fmt(e.created_at) }}</td>
        <td>{{ label(e.kind.value) }}</td>
        <td>{{ e.actor_email or '—' }}</td>
        <td class="mono">{{ e.ip or '—' }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
</section>

{% if contract.legal_notice %}
<section>
  <h2>Consentimiento aceptado</h2>
  <p class="notice">{{ contract.legal_notice }}</p>
</section>
{% endif %}

<footer>
  Certificado generado automáticamente por CubeBooks el {{ fmt(now) }} (UTC).
  Las marcas de tiempo se registran en tiempo universal coordinado.
</footer>
</body></html>
"""

CERTIFICATE_CSS = """
@page { size: A4; margin: 18mm 16mm; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif;
  font-size: 10px; color: #1f2328; line-height: 1.5; }
header { display: flex; align-items: center; gap: 14px;
  border-bottom: 2px solid #1f2328; padding-bottom: 12px; margin-bottom: 18px; }
.logo { max-height: 44px; max-width: 150px; }
h1 { font-size: 17px; margin: 0 0 2px; letter-spacing: -0.2px; }
.sub { color: #6a7078; font-size: 10px; }
section { margin-bottom: 18px; }
h2 { font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px;
  color: #6a7078; margin: 0 0 7px; }
table { width: 100%; border-collapse: collapse; }
.kv th { width: 34%; text-align: left; font-weight: 600; color: #4a5058;
  padding: 3px 8px 3px 0; vertical-align: top; }
.kv td { padding: 3px 0; vertical-align: top; }
.kv.signer { border: 1px solid #e3e6ea; border-radius: 4px;
  padding: 8px 10px; margin-bottom: 9px; }
.events th { text-align: left; background: #f4f6f8; padding: 5px 6px;
  font-size: 9px; text-transform: uppercase; letter-spacing: 0.4px; color: #4a5058; }
.events td { padding: 4px 6px; border-bottom: 1px solid #eceef1; }
.mono { font-family: "SFMono-Regular", Consolas, monospace; font-size: 9px; }
.break { word-break: break-all; }
.nowrap { white-space: nowrap; }
.small { font-size: 8.5px; color: #4a5058; }
.note { color: #6a7078; font-size: 8.5px; margin: 6px 0 0; }
.notice { white-space: pre-line; background: #f7f8fa; border-left: 3px solid #d3d7dd;
  padding: 8px 10px; margin: 0; font-size: 9px; }
footer { margin-top: 22px; border-top: 1px solid #eceef1; padding-top: 8px;
  font-size: 8.5px; color: #8a8f98; }
"""


def _fmt(value: datetime | None) -> str:
    """Timestamps are naive UTC throughout the codebase (app.db.base.utcnow)."""
    return value.strftime("%d/%m/%Y %H:%M:%S") if value else "—"


def _signer_status(signer: ContractSigner) -> str:
    return {
        "signed": "Firmado",
        "declined": "Rechazado",
    }.get(signer.status.value, "Pendiente")


def _signature_method(signer: ContractSigner) -> str:
    if signer.signature_kind is None:
        return "—"
    return (
        "Firma manuscrita digitalizada"
        if signer.signature_kind.value == "drawn"
        else "Firma tecleada"
    )


async def render_certificate_pdf(
    db: AsyncSession,
    contract: Contract,
    signers: list[ContractSigner],
    events: list[ContractEvent],
    body_sha256: str | None,
    now: datetime,
) -> bytes:
    """Render the audit-trail certificate. Caller must hold the tenant context."""
    try:
        from weasyprint import HTML
    except Exception as exc:  # missing system libs (pango/cairo)
        raise InvalidStateError(
            "PDF engine unavailable: WeasyPrint system libraries not installed"
        ) from exc

    from app.modules.invoicing.pdf import _safe_url_fetcher, get_logo_data_uri

    company: CompanySettings = await get_setting(db, "company")
    logo = await get_logo_data_uri(db, company)

    html = _env.from_string(CERTIFICATE_HTML).render(
        css=CERTIFICATE_CSS,
        company=company,
        contract=contract,
        signers=signers,
        events=events,
        body_sha256=body_sha256,
        now=now,
        fmt=_fmt,
        label=lambda kind: EVENT_LABELS.get(kind, kind),
        signer_status=_signer_status,
        signature_method=_signature_method,
        logo=logo,
    )
    return HTML(string=html, url_fetcher=_safe_url_fetcher).write_pdf()
