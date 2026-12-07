"""arXiv client tests: respx-mocked API, parsing, retries, rate limiting."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
import respx

from app.arxiv import ARXIV_API_URL, ArxivError, RateLimiter, parse_search_feed
from tests.helpers import ARXIV_FEED, make_arxiv_client


class FakeClock:
    """Deterministic clock + sleep recorder for RateLimiter tests."""

    def __init__(self) -> None:
        self.now_value = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.now_value

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now_value += seconds


# -- parsing -------------------------------------------------------------


def test_parse_feed_normalises_and_strips_versions() -> None:
    papers = parse_search_feed(ARXIV_FEED)
    assert len(papers) == 2

    first = papers[0]
    assert first.arxiv_id == "1706.03762"  # v7 stripped
    assert first.title == "Attention Is All You Need"  # wrapped lines collapsed
    assert first.authors == ["Ashish Vaswani", "Noam Shazeer"]
    assert first.published == datetime(2017, 6, 12, 17, 57, 34, tzinfo=UTC)
    assert first.pdf_url == "http://arxiv.org/pdf/1706.03762v7"

    second = papers[1]
    assert second.arxiv_id == "cs/0112017"  # legacy id, no version to strip
    assert second.pdf_url == "https://arxiv.org/pdf/cs/0112017"  # fallback link


def test_parse_feed_malformed_raises() -> None:
    with pytest.raises(ArxivError):
        parse_search_feed("<feed><unclosed>")


# -- search over HTTP ----------------------------------------------------


@respx.mock
async def test_search_parses_papers() -> None:
    respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    client = make_arxiv_client()
    papers = await client.search("distributed systems", 2)
    assert len(papers) == 2
    assert papers[0].title == "Attention Is All You Need"


@respx.mock
async def test_search_sends_expected_params() -> None:
    route = respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(200, text=ARXIV_FEED))
    client = make_arxiv_client()
    await client.search("distributed systems", 7)
    params = route.calls[-1].request.url.params
    assert params["search_query"] == "all:distributed systems"
    assert params["max_results"] == "7"


@respx.mock
async def test_fetch_pdf_returns_bytes() -> None:
    respx.get("https://arxiv.org/pdf/1706.03762v7").mock(
        return_value=httpx.Response(200, content=b"%PDF-1.4 fake")
    )
    client = make_arxiv_client()
    data = await client.fetch_pdf("https://arxiv.org/pdf/1706.03762v7")
    assert data == b"%PDF-1.4 fake"


# -- retries --------------------------------------------------------------


@respx.mock
async def test_retries_on_429_then_succeeds() -> None:
    route = respx.get(ARXIV_API_URL).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, text=ARXIV_FEED)]
    )
    client = make_arxiv_client()
    papers = await client.search("x")
    assert len(papers) == 2
    assert route.call_count == 2


@respx.mock
async def test_retries_on_5xx() -> None:
    route = respx.get(ARXIV_API_URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(500),
            httpx.Response(200, text=ARXIV_FEED),
        ]
    )
    client = make_arxiv_client()
    papers = await client.search("x")
    assert papers
    assert route.call_count == 3


@respx.mock
async def test_raises_when_retries_exhausted() -> None:
    route = respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(500))
    client = make_arxiv_client(max_retries=2)
    with pytest.raises(httpx.HTTPStatusError):
        await client.search("x")
    assert route.call_count == 3  # initial attempt + 2 retries


@respx.mock
async def test_other_4xx_fails_fast() -> None:
    route = respx.get(ARXIV_API_URL).mock(return_value=httpx.Response(400))
    client = make_arxiv_client(max_retries=3)
    with pytest.raises(httpx.HTTPStatusError):
        await client.search("x")
    assert route.call_count == 1


# -- rate limiter ----------------------------------------------------------


async def test_rate_limiter_first_acquire_is_immediate() -> None:
    clock = FakeClock()
    limiter = RateLimiter(5.0, clock=clock.now, sleep=clock.sleep)
    await limiter.acquire()
    assert clock.slept == []


async def test_rate_limiter_enforces_min_interval() -> None:
    clock = FakeClock()
    limiter = RateLimiter(5.0, clock=clock.now, sleep=clock.sleep)
    await limiter.acquire()
    await limiter.acquire()
    await limiter.acquire()
    assert clock.slept == [5.0, 5.0]
    assert clock.now_value == 10.0


async def test_rate_limiter_no_wait_when_interval_elapsed() -> None:
    clock = FakeClock()
    limiter = RateLimiter(5.0, clock=clock.now, sleep=clock.sleep)
    await limiter.acquire()
    clock.now_value += 10.0
    await limiter.acquire()
    assert clock.slept == []
