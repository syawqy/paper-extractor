"""Async arXiv API client: search, PDF download, politeness and retries.

arXiv asks for ~3 seconds between API calls, so every request goes through
an injectable :class:`RateLimiter` and transient failures (429/5xx) are
retried with exponential backoff. The clock, the sleeper and the HTTP
client are all constructor-injected, which keeps the tests deterministic.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx

from .schemas import Paper

ARXIV_API_URL = "https://export.arxiv.org/api/query"
_PDF_LINK_TITLE = "pdf"
_VERSION_SUFFIX = re.compile(r"v\d+$")
_ATOM = "{http://www.w3.org/2005/Atom}"


class ArxivError(RuntimeError):
    """Raised when arXiv returns something structurally unusable."""


class RateLimiter:
    """Enforce a minimum interval between consecutive requests.

    ``clock`` and ``sleep`` are injectable so tests can advance a fake
    clock instead of waiting for real seconds.
    """

    def __init__(
        self,
        min_interval: float,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    async def acquire(self) -> None:
        """Block until it is polite to send the next request."""
        now = self._clock()
        if self._last is not None:
            wait = self._last + self._min_interval - now
            if wait > 0:
                await self._sleep(wait)
        self._last = self._clock()


class ArxivClient:
    """Thin async wrapper around the arXiv query API."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        rate_limiter: RateLimiter,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._http = http
        self._rate_limiter = rate_limiter
        self._max_retries = max_retries
        self._retry_base_delay = retry_base_delay
        self._sleep = sleep

    async def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        """GET with rate limiting; retries 429/5xx with exponential backoff."""
        last: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            await self._rate_limiter.acquire()
            response = await self._http.get(url, params=params)
            if response.status_code == 200:
                return response
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()  # other 4xx: fail fast
            last = response
            if attempt < self._max_retries:
                await self._sleep(self._retry_base_delay * (2**attempt))
        assert last is not None  # the loop body ran at least once
        last.raise_for_status()
        raise ArxivError("unreachable")  # pragma: no cover

    async def search(self, query: str, max_results: int = 10) -> list[Paper]:
        """Search arXiv for ``all:<query>`` and return validated papers."""
        params = {
            "search_query": f"all:{query}",
            "start": "0",
            "max_results": str(max_results),
        }
        response = await self._get(ARXIV_API_URL, params)
        return parse_search_feed(response.text)

    async def fetch_pdf(self, url: str) -> bytes:
        """Download a paper PDF (also rate limited)."""
        response = await self._get(url)
        return response.content


def parse_search_feed(xml_text: str) -> list[Paper]:
    """Parse an arXiv Atom feed into validated :class:`Paper` models."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ArxivError("arXiv returned malformed XML") from exc
    return [_parse_entry(entry) for entry in root.iter(f"{_ATOM}entry")]


def _arxiv_id_from_abs_url(raw_id: str) -> str:
    """Extract the id from an entry ``<id>`` URL.

    Keeps legacy ids intact (``http://arxiv.org/abs/cs/0112017v1`` ->
    ``cs/0112017``) and strips version suffixes from modern ids.
    """
    for prefix in ("https://arxiv.org/abs/", "http://arxiv.org/abs/"):
        if raw_id.startswith(prefix):
            return _VERSION_SUFFIX.sub("", raw_id[len(prefix) :])
    return _VERSION_SUFFIX.sub("", raw_id.rsplit("/", 1)[-1])


def _parse_entry(entry: ET.Element) -> Paper:
    raw_id = _entry_text(entry, f"{_ATOM}id")
    if not raw_id:
        raise ArxivError("arXiv entry without <id>")
    arxiv_id = _arxiv_id_from_abs_url(raw_id)

    authors = [
        name
        for author in entry.findall(f"{_ATOM}author")
        if (name := _entry_text(author, f"{_ATOM}name"))
    ]

    published_raw = _entry_text(entry, f"{_ATOM}published")
    try:
        published = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ArxivError(f"bad <published> value: {published_raw!r}") from exc

    pdf_url = ""
    for link in entry.findall(f"{_ATOM}link"):
        href = link.get("href")
        if link.get("title") == _PDF_LINK_TITLE and href:
            pdf_url = href
            break
    if not pdf_url:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"

    return Paper(
        arxiv_id=arxiv_id,
        title=_entry_text(entry, f"{_ATOM}title"),
        authors=authors,
        published=published,
        abs_url=raw_id,
        pdf_url=pdf_url,
    )


def _entry_text(parent: ET.Element, tag: str) -> str:
    """Text of a child element, whitespace-collapsed (arXiv titles wrap lines)."""
    element = parent.find(tag)
    if element is None or element.text is None:
        return ""
    return " ".join(element.text.split())
