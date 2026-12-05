"""What the built-in invoice template prints about the customer.

Rendered to HTML only, so it runs without WeasyPrint's system libraries.
"""

from app.core.settings_service import CompanySettings
from app.modules.invoicing.pdf import (
    DEFAULT_TEMPLATE_CSS,
    DEFAULT_TEMPLATE_HTML,
    _env,
    _sample_context,
)


def _render_html() -> str:
    context = _sample_context()
    context.update({
        "company": CompanySettings(email="facturas@emisor.ad"),
        "logo_src": None,
    })
    css = _env.from_string(DEFAULT_TEMPLATE_CSS).render(**context)
    return _env.from_string(DEFAULT_TEMPLATE_HTML).render(css=css, **context)


def test_the_customer_email_is_not_printed():
    html = _render_html()
    assert "info@ejemplo.ad" not in html


def test_the_customer_phone_and_the_issuer_email_still_are():
    html = _render_html()
    assert "+376 800 800" in html
    assert "facturas@emisor.ad" in html
