"""One integration test against the real arXiv API (no mocks, real network).

Runs as part of the normal suite: the VPS has outbound internet, and this
proves the client works against the live API, not just fixtures.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.arxiv import ArxivClient, RateLimiter


@pytest.mark.integration
async def test_real_arxiv_search_and_pdf_download() -> None:
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
        arxiv = ArxivClient(
            http,
            rate_limiter=RateLimiter(3.0, clock=time.monotonic, sleep=asyncio.sleep),
            sleep=asyncio.sleep,
        )

        papers = await arxiv.search("distributed systems", max_results=3)
        assert papers, "arXiv returned no papers"

        first = papers[0]
        assert first.title
        assert first.authors
        assert first.published.tzinfo is not None
        assert first.pdf_url.startswith("http")

        pdf = await arxiv.fetch_pdf(first.pdf_url)
        assert pdf.startswith(b"%PDF")
