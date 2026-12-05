"""GET /settings/company/logo answers 204 (not 404) while there is no logo."""

from types import SimpleNamespace


def test_logo_endpoint_is_204_without_a_logo(client, admin, monkeypatch):
    async def no_logo(db, key):
        return SimpleNamespace(logo_document_id=None)

    monkeypatch.setattr("app.core.settings_service.get_setting", no_logo)
    response = client.get("/api/settings/company/logo")
    assert response.status_code == 204
    assert response.content == b""
