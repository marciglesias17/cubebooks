"""Regression: persisting two byte-identical rendered PDFs must reuse the
stored Document instead of violating the (organization_id, sha256) unique
constraint (which surfaced as a 500 on the invoice PDF endpoint)."""

import pytest
from sqlalchemy import select

from app.db.models.documents import Document
from app.db.models.orgs import Organization
from app.db.session import async_session
from app.db.tenancy import tenant_context
from app.modules.invoicing.pdf import persist_pdf_document


@pytest.mark.anyio
async def test_identical_pdfs_reuse_document(client, admin):
    async with async_session() as db:
        org_id = (await db.execute(select(Organization))).scalars().first().id
        with tenant_context(org_id):
            payload = b"%PDF-1.4 identical bytes for two documents"
            first = await persist_pdf_document(db, payload, "A.pdf")
            await db.flush()
            # Second call with the same bytes must NOT insert a duplicate row.
            second = await persist_pdf_document(db, payload, "B.pdf")
            assert second.id == first.id
            await db.commit()

        with tenant_context(org_id):
            rows = (await db.execute(
                select(Document).where(Document.sha256 == first.sha256)
            )).scalars().all()
            assert len(rows) == 1
