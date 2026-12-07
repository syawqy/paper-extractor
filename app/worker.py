"""ARQ background worker: downloads PDFs and extracts text off the request path.

Flow: the web app inserts a ``pending`` job and enqueues ``extract_pdf_job``
on Redis. The ARQ worker picks it up, moves it through ``processing`` to
``done`` (or ``failed``), and writes the extraction back to SQLite.

Why ARQ instead of Celery: ARQ is async-native (one event loop, no separate
sync worker process model), tiny, and Redis is already in the stack for the
queue — Celery would add a second runtime for no gain here.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, ClassVar

import httpx
from arq.connections import RedisSettings

from .arxiv import ArxivClient, RateLimiter
from .extract import ExtractionError, extract_pdf
from .schemas import Extraction
from .settings import load_settings
from .storage import Storage

logger = logging.getLogger(__name__)

_storage: Storage | None = None
_arxiv: ArxivClient | None = None
_http: httpx.AsyncClient | None = None


async def run_extraction(storage: Storage, arxiv: ArxivClient, job_id: int) -> Extraction:
    """Core pipeline for one job: processing -> fetch PDF -> extract -> done.

    Marked ``failed`` (with the error message) before re-raising, so a job
    that exhausts its ARQ retries still shows a useful status in the UI.
    """
    job = await storage.get_job(job_id)
    if job is None:
        raise ExtractionError(f"job {job_id} not found")
    paper = await storage.get_paper(job.arxiv_id)
    if paper is None:
        raise ExtractionError(f"paper {job.arxiv_id} not found")

    await storage.set_job_status(job_id, "processing")
    try:
        pdf_bytes = await arxiv.fetch_pdf(paper.pdf_url)
        extraction = extract_pdf(pdf_bytes)
    except Exception as exc:
        await storage.set_job_status(job_id, "failed", error=str(exc))
        raise

    await storage.save_extraction(job_id, extraction)
    await storage.set_job_status(job_id, "done")
    logger.info(
        "job %s done: %s pages, %s words", job_id, extraction.page_count, extraction.word_count
    )
    return extraction


async def extract_pdf_job(ctx: object, job_id: int) -> dict[str, Any]:
    """ARQ entry point registered in :class:`WorkerSettings`."""
    if _storage is None or _arxiv is None:
        raise RuntimeError("worker resources are not started")
    extraction = await run_extraction(_storage, _arxiv, job_id)
    return {
        "job_id": job_id,
        "page_count": extraction.page_count,
        "word_count": extraction.word_count,
    }


async def startup(ctx: dict[str, Any]) -> None:
    """Create process-wide resources when the worker boots."""
    global _storage, _arxiv, _http
    settings = load_settings()
    _storage = await Storage.connect(settings.db_path)
    _http = httpx.AsyncClient(timeout=settings.http_timeout, follow_redirects=True)
    _arxiv = ArxivClient(
        _http,
        rate_limiter=RateLimiter(
            settings.arxiv_min_interval, clock=time.monotonic, sleep=asyncio.sleep
        ),
        sleep=asyncio.sleep,
    )
    logger.info("worker started (db=%s)", settings.db_path)


async def shutdown(ctx: dict[str, Any]) -> None:
    """Close resources when the worker stops."""
    global _storage, _arxiv, _http
    if _storage is not None:
        await _storage.close()
    if _http is not None:
        await _http.aclose()
    _storage = _arxiv = _http = None


class WorkerSettings:
    """ARQ settings consumed by ``arq app.worker.WorkerSettings``."""

    functions: ClassVar[list[Any]] = [extract_pdf_job]
    on_startup = startup
    on_shutdown = shutdown
    max_tries = 3
    redis_settings = RedisSettings.from_dsn(load_settings().redis_url)
