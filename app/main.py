"""FastAPI application: REST API + Jinja2/HTMX server-rendered UI.

Endpoints come in two flavours that share the same helpers:

* HTML/HTMX — ``/``, ``/search``, ``POST /papers/{id}/extract``,
  ``GET /jobs/{id}/status``, download routes. The UI is progressive:
  every HTMX interaction also works as a plain form POST/GET.
* REST JSON — ``/api/search``, ``POST /api/papers/{id}/extract``,
  ``GET /api/jobs/{id}``. OpenAPI docs are free at ``/docs``.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .arxiv import ArxivClient, ArxivError, RateLimiter
from .queue import JobQueue, create_queue
from .schemas import Extraction, Job, JobResponse, Paper, SearchResponse
from .settings import Settings, load_settings
from .storage import Storage

logger = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).with_name("templates")
_STATIC_DIR = Path(__file__).with_name("static")


def create_app(settings: Settings | None = None, *, pool: JobQueue | None = None) -> FastAPI:
    """App factory. ``pool`` is injectable for tests (a fake ARQ pool)."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        storage = await Storage.connect(settings.db_path)
        http = httpx.AsyncClient(timeout=settings.http_timeout, follow_redirects=True)
        arxiv = ArxivClient(
            http,
            rate_limiter=RateLimiter(
                settings.arxiv_min_interval, clock=time.monotonic, sleep=asyncio.sleep
            ),
            sleep=asyncio.sleep,
        )
        queue = pool or await create_queue(settings.redis_url)
        app.state.storage = storage
        app.state.arxiv = arxiv
        app.state.pool = queue
        logger.info("web app ready (db=%s, redis=%s)", settings.db_path, settings.redis_url)
        try:
            yield
        finally:
            await queue.aclose()
            await http.aclose()
            await storage.close()

    app = FastAPI(
        title="Paper Extractor",
        version="1.0.0",
        description=(
            "Search arXiv for a topic, queue PDF extraction jobs on an ARQ worker, "
            "and download structured JSON/CSV results."
        ),
        lifespan=lifespan,
    )
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

    async def search_and_store(query: str, max_results: int) -> list[Paper]:
        storage: Storage = app.state.storage
        arxiv: ArxivClient = app.state.arxiv
        papers = await arxiv.search(query, max_results)
        await storage.upsert_papers(papers)
        return papers

    async def enqueue_extraction(arxiv_id: str) -> tuple[Job, Paper]:
        # Legacy arXiv ids contain a slash (e.g. "cs/0112017"); the path
        # converter may hand us the percent-encoded form.
        arxiv_id = unquote(arxiv_id)
        storage: Storage = app.state.storage
        paper = await storage.get_paper(arxiv_id)
        if paper is None:
            raise HTTPException(
                status_code=404,
                detail=f"paper {arxiv_id!r} is not stored — search for it first",
            )
        job = await storage.create_job(arxiv_id)
        await app.state.pool.enqueue_job("extract_pdf_job", job.id)
        return job, paper

    def job_payload(job: Job, paper: Paper, extraction: Extraction | None) -> dict[str, Any]:
        return {
            "job": job.model_dump(mode="json"),
            "paper": paper.model_dump(mode="json"),
            "extraction": extraction.model_dump(mode="json") if extraction else None,
        }

    async def require_done(job_id: int) -> tuple[Job, Paper, Extraction]:
        storage: Storage = app.state.storage
        pair = await storage.get_job_with_paper(job_id)
        if pair is None:
            raise HTTPException(status_code=404, detail=f"job {job_id} not found")
        job, paper = pair
        extraction = await storage.get_extraction(job_id)
        if job.status != "done" or extraction is None:
            raise HTTPException(
                status_code=409,
                detail=f"job {job_id} is not done yet (status: {job.status})",
            )
        return job, paper, extraction

    # -- HTML pages & HTMX fragments ------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def index(
        request: Request,
        q: str = "",
        max_results: int = Query(default=settings.default_max_results, ge=1, le=50),
    ) -> Response:
        papers: list[Paper] = []
        error: str | None = None
        if q.strip():
            try:
                papers = await search_and_store(q.strip(), max_results)
            except ArxivError as exc:
                error = str(exc)
        storage: Storage = app.state.storage
        jobs = await storage.list_jobs_with_paper(20)
        jobs_with_results = [
            (job, paper, await storage.get_extraction(job.id)) for job, paper in jobs
        ]
        return templates.TemplateResponse(
            request,
            "index.html",
            {"q": q, "papers": papers, "jobs": jobs_with_results, "error": error},
        )

    @app.get("/search", response_class=HTMLResponse)
    async def search(
        request: Request,
        q: str = "",
        max_results: int = Query(default=settings.default_max_results, ge=1, le=50),
    ) -> HTMLResponse:
        if not q.strip():
            return templates.TemplateResponse(request, "_results.html", {"papers": [], "q": q})
        try:
            papers = await search_and_store(q.strip(), max_results)
        except ArxivError as exc:
            return HTMLResponse(f'<div id="results"><p class="empty">arXiv error: {exc}</p></div>')
        return templates.TemplateResponse(request, "_results.html", {"papers": papers, "q": q})

    @app.post("/papers/{arxiv_id:path}/extract", response_class=HTMLResponse)
    async def extract(request: Request, arxiv_id: str) -> Response:
        job, paper = await enqueue_extraction(arxiv_id)
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request, "_job.html", {"job": job, "paper": paper, "extraction": None}
            )
        return JSONResponse(
            {"job_id": job.id, "status": job.status, "arxiv_id": arxiv_id},
            status_code=201,
        )

    @app.get("/jobs/{job_id}/status", response_class=HTMLResponse)
    async def job_status(request: Request, job_id: int) -> HTMLResponse:
        storage: Storage = app.state.storage
        pair = await storage.get_job_with_paper(job_id)
        if pair is None:
            raise HTTPException(status_code=404, detail=f"job {job_id} not found")
        job, paper = pair
        extraction = await storage.get_extraction(job_id) if job.status == "done" else None
        return templates.TemplateResponse(
            request, "_job.html", {"job": job, "paper": paper, "extraction": extraction}
        )

    @app.get("/jobs/{job_id}/download.json")
    async def download_json(job_id: int) -> JSONResponse:
        job, paper, extraction = await require_done(job_id)
        return JSONResponse(
            job_payload(job, paper, extraction),
            headers={"Content-Disposition": f'attachment; filename="job-{job_id}.json"'},
        )

    @app.get("/jobs/{job_id}/download.csv")
    async def download_csv(job_id: int) -> Response:
        job, paper, extraction = await require_done(job_id)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "job_id",
                "arxiv_id",
                "paper_title",
                "authors",
                "published",
                "pdf_url",
                "pdf_title",
                "pdf_author",
                "page_count",
                "word_count",
                "text",
            ]
        )
        writer.writerow(
            [
                job.id,
                paper.arxiv_id,
                paper.title,
                "; ".join(paper.authors),
                paper.published.isoformat(),
                paper.pdf_url,
                extraction.title or "",
                extraction.author or "",
                extraction.page_count,
                extraction.word_count,
                extraction.text,
            ]
        )
        return Response(
            buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="job-{job_id}.csv"'},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # -- REST API (JSON) -------------------------------------------------

    @app.get("/api/search", response_model=SearchResponse)
    async def api_search(
        q: str = Query(min_length=1),
        max_results: int = Query(default=settings.default_max_results, ge=1, le=50),
    ) -> SearchResponse:
        try:
            papers = await search_and_store(q, max_results)
        except ArxivError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return SearchResponse(query=q, papers=papers)

    @app.post("/api/papers/{arxiv_id:path}/extract", response_model=Job, status_code=201)
    async def api_extract(arxiv_id: str) -> Job:
        job, _ = await enqueue_extraction(arxiv_id)
        return job

    @app.get("/api/jobs/{job_id}", response_model=JobResponse)
    async def api_job(job_id: int) -> JobResponse:
        storage: Storage = app.state.storage
        pair = await storage.get_job_with_paper(job_id)
        if pair is None:
            raise HTTPException(status_code=404, detail=f"job {job_id} not found")
        job, paper = pair
        extraction = await storage.get_extraction(job_id) if job.status == "done" else None
        return JobResponse(job=job, paper=paper, extraction=extraction)

    return app
