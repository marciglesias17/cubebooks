"""Turnstile is enforced only when both the secret and the site key are set."""


from app.core import turnstile
from app.core.config import InfraSettings


def _use(monkeypatch, **values):
    infra = InfraSettings(**values)
    monkeypatch.setattr(turnstile, "get_infra", lambda: infra)
    monkeypatch.setattr("app.modules.auth.router.get_infra", lambda: infra)


async def test_no_secret_means_disabled(monkeypatch):
    _use(monkeypatch, turnstile_secret="", turnstile_sitekey="key")
    assert await turnstile.verify_turnstile(None) is True


async def test_secret_without_sitekey_is_ignored_with_a_warning(monkeypatch, caplog):
    _use(monkeypatch, turnstile_secret="secret", turnstile_sitekey="")
    with caplog.at_level("WARNING"):
        assert await turnstile.verify_turnstile(None) is True
    assert "TURNSTILE_SITEKEY" in caplog.text


async def test_secret_and_sitekey_require_a_token(monkeypatch):
    _use(monkeypatch, turnstile_secret="secret", turnstile_sitekey="key")
    assert await turnstile.verify_turnstile(None) is False


def test_public_config_exposes_the_sitekey_only_when_enforced(client, monkeypatch):
    _use(monkeypatch, turnstile_secret="secret", turnstile_sitekey="key")
    assert client.get("/api/auth/config").json() == {"turnstile_site_key": "key"}
    _use(monkeypatch, turnstile_secret="secret", turnstile_sitekey="")
    assert client.get("/api/auth/config").json() == {"turnstile_site_key": None}
    _use(monkeypatch, turnstile_secret="", turnstile_sitekey="key")
    assert client.get("/api/auth/config").json() == {"turnstile_site_key": None}
