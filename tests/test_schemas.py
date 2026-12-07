"""Pydantic v2 strictness: coercion, literals, frozen models, JSON round-trips."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas import Extraction, Job, Paper


def paper_kwargs() -> dict[str, Any]:
    return {
        "arxiv_id": "1706.03762",
        "title": "Attention Is All You Need",
        "authors": ["Ashish Vaswani"],
        "published": datetime(2017, 6, 12, 17, 57, 34, tzinfo=UTC),
        "abs_url": "http://arxiv.org/abs/1706.03762",
        "pdf_url": "http://arxiv.org/pdf/1706.03762",
    }


def job_kwargs() -> dict[str, Any]:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    return {
        "id": 1,
        "arxiv_id": "1706.03762",
        "status": "pending",
        "error": None,
        "created_at": now,
        "updated_at": now,
    }


def test_paper_roundtrip_json() -> None:
    paper = Paper(**paper_kwargs())
    assert Paper.model_validate_json(paper.model_dump_json()) == paper


def test_paper_rejects_empty_id() -> None:
    with pytest.raises(ValidationError):
        Paper(**{**paper_kwargs(), "arxiv_id": ""})


def test_paper_strict_rejects_int_for_str() -> None:
    with pytest.raises(ValidationError):
        Paper(**{**paper_kwargs(), "arxiv_id": 1706})


def test_paper_is_frozen() -> None:
    paper = Paper(**paper_kwargs())
    with pytest.raises(ValidationError):
        paper.title = "something else"


def test_job_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        Job(**{**job_kwargs(), "status": "exploded"})


def test_job_accepts_every_status() -> None:
    for status in ("pending", "processing", "done", "failed"):
        job = Job(**{**job_kwargs(), "status": status})
        assert job.status == status


def test_extraction_rejects_negative_page_count() -> None:
    with pytest.raises(ValidationError):
        Extraction(title=None, author=None, page_count=-1, word_count=0, text="")


def test_extraction_defaults_are_none() -> None:
    extraction = Extraction(page_count=0, word_count=0, text="")
    assert extraction.title is None
    assert extraction.author is None
