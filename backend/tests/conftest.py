"""Test fixtures: isolated SQLite DB per session, deterministic admin login,
arq queue stubbed out (no Redis needed)."""

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmpdir = tempfile.mkdtemp(prefix="cubebooks-test-")
os.environ["CUBEBOOKS_DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmpdir}/test.db"
os.environ["CUBEBOOKS_DOCS_PATH"] = f"{_tmpdir}/docs"
os.environ["CUBEBOOKS_ADMIN_EMAIL"] = "admin@example.com"
os.environ["CUBEBOOKS_ADMIN_PASSWORD"] = "test-password-123"
# HS256 wants a key of at least 32 bytes; a shorter one makes PyJWT warn on every token.
os.environ["CUBEBOOKS_SECRET_KEY"] = "test-secret-key-for-the-suite-0123456789abcdef"


class _StubQueue:
    """Collects enqueued jobs instead of talking to Redis."""

    def __init__(self):
        self.jobs: list[tuple] = []

    async def enqueue_job(self, name: str, *args, **kwargs):
        self.jobs.append((name, args))


stub_queue = _StubQueue()


@pytest.fixture(scope="session")
def client():
    import app.core.queue as queue_module
    import app.modules.expenses.router as expenses_router_module
    from app.main import app

    async def fake_get_arq():
        return stub_queue

    # Two stubs on purpose: the expenses router keeps a private get_arq, every
    # other enqueue path resolves app.core.queue.get_arq at call time. Without
    # the second one those paths retry a real Redis connection on every import.
    expenses_router_module.get_arq = fake_get_arq
    queue_module.get_arq = fake_get_arq

    with TestClient(app) as test_client:
        # Tests that hit the API get their org from the auth dependency; tests
        # that use async_session directly (service/task tests) rely on this
        # process-wide default pointing at the bootstrap organization.
        import asyncio

        from sqlalchemy import select

        from app.db.models.orgs import Organization
        from app.db.session import async_session
        from app.db.tenancy import set_current_org

        async def _default_org():
            async with async_session() as db:
                return (await db.execute(select(Organization))).scalars().first().id

        set_current_org(asyncio.run(_default_org()))
        yield test_client


@pytest.fixture(scope="session")
def admin(client):
    response = client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "test-password-123"},
    )
    assert response.status_code == 200, response.text
    return response.json()
