"""Storage tests: paper upserts, job lifecycle, extractions."""

from __future__ import annotations

from app.schemas import Extraction
from app.storage import Storage
from tests.helpers import make_paper


async def test_paper_roundtrip(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    loaded = await storage.get_paper(paper.arxiv_id)
    assert loaded == paper


async def test_upsert_updates_existing_row(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    updated = paper.model_copy(update={"title": "Attention Is All You Need (v2)"})
    await storage.upsert_papers([updated])
    loaded = await storage.get_paper(paper.arxiv_id)
    assert loaded is not None
    assert loaded.title == "Attention Is All You Need (v2)"


async def test_job_lifecycle(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])

    job = await storage.create_job(paper.arxiv_id)
    assert job.status == "pending"
    assert job.id >= 1

    await storage.set_job_status(job.id, "processing")
    mid = await storage.get_job(job.id)
    assert mid is not None and mid.status == "processing"

    extraction = Extraction(
        title="Transformer", author=None, page_count=3, word_count=500, text="x" * 10
    )
    await storage.save_extraction(job.id, extraction)
    await storage.set_job_status(job.id, "done")

    final = await storage.get_job(job.id)
    assert final is not None and final.status == "done"
    stored = await storage.get_extraction(job.id)
    assert stored == extraction


async def test_failed_job_keeps_error(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    job = await storage.create_job(paper.arxiv_id)
    await storage.set_job_status(job.id, "failed", error="PDF download failed")
    loaded = await storage.get_job(job.id)
    assert loaded is not None
    assert loaded.status == "failed"
    assert loaded.error == "PDF download failed"


async def test_get_job_with_paper_and_list(storage: Storage) -> None:
    paper = make_paper()
    await storage.upsert_papers([paper])
    first = await storage.create_job(paper.arxiv_id)
    second = await storage.create_job(paper.arxiv_id)

    pair = await storage.get_job_with_paper(first.id)
    assert pair is not None
    job, loaded_paper = pair
    assert job.id == first.id
    assert loaded_paper.arxiv_id == paper.arxiv_id

    listing = await storage.list_jobs_with_paper(10)
    assert [job.id for job, _ in listing] == [second.id, first.id]  # newest first


async def test_missing_rows_return_none(storage: Storage) -> None:
    assert await storage.get_paper("9999.99999") is None
    assert await storage.get_job(999) is None
    assert await storage.get_job_with_paper(999) is None
    assert await storage.get_extraction(999) is None
    assert await storage.list_jobs_with_paper() == []
