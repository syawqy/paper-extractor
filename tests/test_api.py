"""HTTP tests: HTML pages, HTMX fragments, REST API, downloads."""

from __future__ import annotations

from typing import Any

import httpx
import respx
from fastapi import FastAPI

from app.arxiv import ARXIV_API_URL
from app.schemas import Extraction
from app.storage import Storage
from tests.conftest import FakePool
from tests.helpers import ARXIV_FEED, make_paper


def _storage(app: FastAPI) -> Storage:
    storage: Storage = app.state.storage
    return storage


def _pool(app: FastAPI) -> FakePool:
    pool: FakePool = app.state.pool
    return pool


async def _done_job(app: FastAPI) -> int:
    """Create a paper + job and drive it to done with a stored extraction."""
    storage = _storage(app)
    paper = make_paper()
    await storage.upsert_papers([paper])
    job = await storage.create_job(paper.arxiv_id)
    await storage.set_job_status(job.id, "processing")
    await storage.save_extraction(
        job.id,
        Extraction(
            title="Transformer",
            author="Vaswani",
            page_count=1,
            word_count=12,
            text="attention is all you need — extracted text",
        ),
    )
    await storage.set_job_status(job.id, "done")
    return job.id


# -- HTML pages ------------------------------------------------------------


@respx.mock
async def test_index_renders_search_page(app_client: httpx.AsyncClient) -> None:
    respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    response = await app_client.get("/")
    assert response.status_code == 200
    assert "Paper Extractor" in response.text
    assert 'hx-get="/search"' in response.text
    assert "No jobs yet" in response.text


@respx.mock
async def test_index_with_query_renders_results(app_client: httpx.AsyncClient) -> None:
    respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    response = await app_client.get("/?q=distributed+systems")
    assert response.status_code == 200
    assert "Attention Is All You Need" in response.text
    assert "Extract PDF" in response.text


async def test_search_empty_query_shows_empty_state(app_client: httpx.AsyncClient) -> None:
    response = await app_client.get("/search?q=")
    assert response.status_code == 200
    assert "No papers found" in response.text


@respx.mock
async def test_search_fragment(app_client: httpx.AsyncClient) -> None:
    respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    response = await app_client.get("/search?q=distributed+systems")
    assert response.status_code == 200
    assert 'id="results"' in response.text
    # Jinja urlencode keeps the slash; the {arxiv_id:path} route accepts it
    assert 'hx-post="/papers/cs/0112017/extract"' in response.text


# -- extraction flow ---------------------------------------------------------


async def test_extract_creates_job_and_enqueues(
    app: FastAPI, app_client: httpx.AsyncClient
) -> None:
    await _storage(app).upsert_papers([make_paper()])
    response = await app_client.post("/papers/1706.03762/extract")
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending"
    assert _pool(app).enqueued == [("extract_pdf_job", (body["job_id"],))]


async def test_extract_htmx_returns_polling_fragment(
    app: FastAPI, app_client: httpx.AsyncClient
) -> None:
    await _storage(app).upsert_papers([make_paper()])
    response = await app_client.post("/papers/1706.03762/extract", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert 'hx-trigger="every 2s"' in response.text
    assert "status-pending" in response.text


async def test_extract_unknown_paper_404(app_client: httpx.AsyncClient) -> None:
    response = await app_client.post("/papers/9999.00001/extract")
    assert response.status_code == 404


async def test_legacy_id_with_slash_extracts(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    await _storage(app).upsert_papers([make_paper("cs/0112017")])
    response = await app_client.post("/papers/cs%2F0112017/extract")
    assert response.status_code == 201
    assert _pool(app).enqueued == [("extract_pdf_job", (response.json()["job_id"],))]


async def test_job_status_polling_then_result(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    storage = _storage(app)
    paper = make_paper()
    await storage.upsert_papers([paper])
    job = await storage.create_job(paper.arxiv_id)
    await storage.set_job_status(job.id, "processing")

    polling = await app_client.get(f"/jobs/{job.id}/status")
    assert polling.status_code == 200
    assert 'hx-trigger="every 2s"' in polling.text  # still polling

    await storage.save_extraction(
        job.id,
        Extraction(title="T", author=None, page_count=1, word_count=5, text="hello world"),
    )
    await storage.set_job_status(job.id, "done")

    final = await app_client.get(f"/jobs/{job.id}/status")
    assert final.status_code == 200
    assert "Download JSON" in final.text
    assert "Download CSV" in final.text
    assert "hello world" in final.text
    assert "hx-trigger" not in final.text  # polling stopped


async def test_download_json(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    job_id = await _done_job(app)
    response = await app_client.get(f"/jobs/{job_id}/download.json")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    payload: dict[str, Any] = response.json()
    assert payload["job"]["id"] == job_id
    assert payload["job"]["status"] == "done"
    assert payload["paper"]["arxiv_id"] == "1706.03762"
    assert payload["extraction"]["page_count"] == 1
    assert payload["extraction"]["title"] == "Transformer"


async def test_download_csv(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    job_id = await _done_job(app)
    response = await app_client.get(f"/jobs/{job_id}/download.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.strip().splitlines()
    assert lines[0].startswith("job_id,arxiv_id,paper_title")
    assert len(lines) == 2
    assert "Transformer" in lines[1]


async def test_download_before_done_conflicts(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    storage = _storage(app)
    await storage.upsert_papers([make_paper()])
    job = await storage.create_job("1706.03762")
    response = await app_client.get(f"/jobs/{job.id}/download.json")
    assert response.status_code == 409


# -- REST API ----------------------------------------------------------------


@respx.mock
async def test_api_search(app_client: httpx.AsyncClient) -> None:
    respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    response = await app_client.get("/api/search?q=consensus&max_results=2")
    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "consensus"
    assert len(body["papers"]) == 2
    assert body["papers"][0]["arxiv_id"] == "1706.03762"
    assert body["papers"][0]["authors"] == ["Ashish Vaswani", "Noam Shazeer"]


async def test_api_job(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    job_id = await _done_job(app)
    response = await app_client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["job"]["status"] == "done"
    assert body["paper"]["arxiv_id"] == "1706.03762"
    assert body["extraction"]["page_count"] == 1


async def test_healthz(app_client: httpx.AsyncClient) -> None:
    response = await app_client.get("/healthz")
    assert response.json() == {"status": "ok"}


async def test_openapi_documents_the_api(app_client: httpx.AsyncClient) -> None:
    response = await app_client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/search" in paths
    assert "/jobs/{job_id}/status" in paths
    assert "/papers/{arxiv_id}/extract" in paths


async def test_index_shows_done_job_results(app: FastAPI, app_client: httpx.AsyncClient) -> None:
    job_id = await _done_job(app)
    response = await app_client.get("/")
    assert response.status_code == 200
    assert f"job-{job_id}" in response.text
    assert "status-done" in response.text
    assert "Download JSON" in response.text
    assert "Download CSV" in response.text
