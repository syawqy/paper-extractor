"""Shared test helpers: PDF builder, arXiv feed fixture, client factories."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app.arxiv import ArxivClient, RateLimiter
from app.schemas import Paper

ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns="http://www.w3.org/2005/Atom">
  <id>https://arxiv.org/api/test</id>
  <title>arXiv Query: search_query=all:distributed systems</title>
  <updated>2026-12-07T00:00:00Z</updated>
  <opensearch:totalResults>2</opensearch:totalResults>
  <opensearch:itemsPerPage>2</opensearch:itemsPerPage>
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>
    <updated>2023-08-02T00:02:41Z</updated>
    <published>2017-06-12T17:57:34Z</published>
    <title>Attention
      Is All
      You Need</title>
    <summary>We propose a new simple network architecture, the Transformer.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:comment>15 pages, 3 figures</arxiv:comment>
    <arxiv:primary_category term="cs.CL" scheme="arxiv"/>
    <link href="http://arxiv.org/abs/1706.03762v7" rel="alternate"/>
    <link href="http://arxiv.org/pdf/1706.03762v7" title="pdf" rel="related"
          type="application/pdf"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/cs/0112017v1</id>
    <updated>2001-12-05T12:00:00Z</updated>
    <published>2001-12-05T12:00:00Z</published>
    <title>An Old-School Paper</title>
    <summary>Legacy identifier format, no pdf link element.</summary>
    <author><name>Jane Doe</name></author>
    <link href="http://arxiv.org/abs/cs/0112017v1" rel="alternate"/>
  </entry>
</feed>
"""


def make_paper(arxiv_id: str = "1706.03762") -> Paper:
    """A valid Paper for storage/job fixtures."""
    return Paper(
        arxiv_id=arxiv_id,
        title="Attention Is All You Need",
        authors=["Ashish Vaswani", "Noam Shazeer"],
        published=datetime(2017, 6, 12, 17, 57, 34, tzinfo=UTC),
        abs_url=f"http://arxiv.org/abs/{arxiv_id}v7",
        pdf_url=f"http://arxiv.org/pdf/{arxiv_id}v7",
    )


def make_arxiv_client(**kwargs: Any) -> ArxivClient:
    """ArxivClient with a zero-interval limiter and instant retry sleeps."""
    options: dict[str, Any] = {"max_retries": 3, "retry_base_delay": 0.0}
    options.update(kwargs)
    http = httpx.AsyncClient()
    limiter = RateLimiter(0.0, clock=time.monotonic, sleep=asyncio.sleep)
    return ArxivClient(http, rate_limiter=limiter, sleep=asyncio.sleep, **options)


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(
    pages: list[list[str]], *, title: str | None = None, author: str | None = None
) -> bytes:
    """Build a minimal valid PDF (one content stream per page, Info dict).

    Hand-rolled so the extraction tests need no extra PDF library and no
    binary fixture file — the bytes are deterministic and inspectable.
    """
    font_id = 3
    info_id = 4
    next_id = 5
    page_ids: list[int] = []
    content_ids: list[int] = []
    for _ in pages:
        page_ids.append(next_id)
        content_ids.append(next_id + 1)
        next_id += 2

    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (
            "<< /Type /Pages /Kids ["
            + " ".join(f"{pid} 0 R" for pid in page_ids)
            + f"] /Count {len(pages)} >>"
        ).encode(),
        font_id: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    info_parts: list[str] = []
    if title is not None:
        info_parts.append(f"/Title ({_pdf_escape(title)})")
    if author is not None:
        info_parts.append(f"/Author ({_pdf_escape(author)})")
    objects[info_id] = ("<< " + " ".join(info_parts) + " >>").encode()

    for index, lines in enumerate(pages):
        page_id, content_id = page_ids[index], content_ids[index]
        commands = ["BT /F1 12 Tf"]
        for row, line in enumerate(lines):
            commands.append(f"72 {720 - 16 * row} Td ({_pdf_escape(line)}) Tj")
        commands.append("ET")
        stream = " ".join(commands).encode()
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
        )

    total_objects = next_id - 1
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for object_id in range(1, total_objects + 1):
        offsets[object_id] = len(out)
        out += f"{object_id} 0 obj\n".encode() + objects[object_id] + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {total_objects + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for object_id in range(1, total_objects + 1):
        out += f"{offsets[object_id]:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {total_objects + 1} /Root 1 0 R /Info {info_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF"
    ).encode()
    return bytes(out)
