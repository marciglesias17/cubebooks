"""Regression tests for the security audit fixes."""

from types import SimpleNamespace

import pytest
from jinja2.exceptions import SecurityError

from app.core.ratelimit import _client_ip
from app.modules.invoicing.pdf import _env, _safe_url_fetcher


def _req(headers, host="10.0.0.9"):
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=host))


def test_writes_are_audited_and_viewable(client, admin):
    """Every mutating request lands in the audit log, and the admin viewer
    returns it — regardless of whether the endpoint calls audit() itself."""
    created = client.post(
        "/api/catalog/payment-methods",
        json={"name": "Audit Trail TX", "kind": "transfer"},
    )
    assert created.status_code == 201, created.text

    page = client.get("/api/audit", params={"entity": "http", "limit": 50}).json()
    assert page["total"] >= 1
    assert any(
        item["action"] in ("POST", "PUT", "PATCH", "DELETE")
        and (item["after"] or {}).get("path")
        for item in page["items"]
    )


def test_client_ip_trusts_last_forwarded_hop():
    """Caddy appends the real peer to X-Forwarded-For, so the last entry wins
    and a client-supplied prefix cannot forge the rate-limit key."""
    assert _client_ip(_req({"x-forwarded-for": "1.1.1.1, 203.0.113.5"})) == "203.0.113.5"
    assert _client_ip(_req({"x-forwarded-for": "203.0.113.9"})) == "203.0.113.9"
    assert _client_ip(_req({})) == "10.0.0.9"


def test_pdf_template_env_is_sandboxed():
    """Panel-editable PDF templates are untrusted; the sandbox must block
    traversal to Python internals (SSTI -> RCE)."""
    for payload in (
        "{{ cycler.__init__.__globals__ }}",
        "{{ ''.__class__.__mro__ }}",
        "{{ self.__init__.__globals__ }}",
    ):
        with pytest.raises(SecurityError):
            _env.from_string(payload).render()


def test_pdf_url_fetcher_blocks_external_resources():
    """A malicious template must not be able to SSRF or read local files via
    <img src=…>; only embedded data: URIs are allowed."""
    for url in ("http://169.254.169.254/", "file:///etc/passwd", "https://evil.test/"):
        with pytest.raises(ValueError):
            _safe_url_fetcher(url)
