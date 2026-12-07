"""Worker pipeline tests: run_extraction + the ARQ entry point."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from app import worker
from app.arxiv import ArxivClient
from app.extract import ExtractionError
from app.storage import Storage
from tests.helpers import make_arxiv_client, make_paper, make_pdf

PDF_BYTES = make_pdf([["Transformer architecture notes"]], title="Transformer", author="Vaswani")


@respx.mock
async def test_run_extraction_success(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    job = await storage.create_job(paper.arxiv_id)

    respx.get(paper.pdf_url).mock(return_value=httpx.Response(200, content=PDF_BYTES))

    arxiv: ArxivClient = make_arxiv_client()
    extraction = await worker.run_extraction(storage, arxiv, job.id)
    assert extraction.title == "Transformer"
    assert extraction.page_count == 1

    stored_job = await storage.get_job(job.id)
    assert stored_job is not None and stored_job.status == "done"
    stored_extraction = await storage.get_extraction(job.id)
    assert stored_extraction is not None
    assert stored_extraction.page_count == 1


@respx.mock
async def test_run_extraction_marks_failed(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    job = await storage.create_job(paper.arxiv_id)

    respx.get(paper.pdf_url).mock(
        return_value=httpx.Response(200, content=b"garbage that is not a pdf")
    )

    arxiv: ArxivClient = make_arxiv_client()
    with pytest.raises(ExtractionError):
        await worker.run_extraction(storage, arxiv, job.id)

    stored = await storage.get_job(job.id)
    assert stored is not None and stored.status == "failed"
    assert stored.error


@respx.mock
async def test_arq_entry_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPER_DB_PATH", str(tmp_path / "worker.db"))
    await worker.startup({})
    try:
        storage = worker._storage
        assert storage is not None
        paper = make_paper()
        await storage.upsert_papers([paper])
        job = await storage.create_job(paper.arxiv_id)

        respx.get(paper.pdf_url).mock(return_value=httpx.Response(200, content=PDF_BYTES))
        result = await worker.extract_pdf_job({}, job.id)
        assert result["job_id"] == job.id
        assert result["page_count"] == 1
    finally:
        await worker.shutdown({})
