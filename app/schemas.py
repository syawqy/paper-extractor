"""Strict Pydantic v2 schemas shared by the API, the storage layer and the worker.

Every model is ``strict=True`` (no implicit coercion) and most are frozen,
so a value that reaches the database or a response has already been
validated exactly once, at the boundary.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

JobStatusValue = Literal["pending", "processing", "done", "failed"]


class Paper(BaseModel):
    """A research paper as described by the arXiv API."""

    model_config = ConfigDict(strict=True, frozen=True)

    arxiv_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    authors: list[str]
    published: datetime
    abs_url: str = Field(min_length=1)
    pdf_url: str = Field(min_length=1)


class Extraction(BaseModel):
    """Text and metadata extracted from a paper's PDF."""

    model_config = ConfigDict(strict=True, frozen=True)

    title: str | None = None
    author: str | None = None
    page_count: int = Field(ge=0)
    word_count: int = Field(ge=0)
    text: str


class Job(BaseModel):
    """A background extraction job: pending -> processing -> done/failed."""

    model_config = ConfigDict(strict=True, frozen=True)

    id: int = Field(ge=1)
    arxiv_id: str = Field(min_length=1)
    status: JobStatusValue
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class SearchResponse(BaseModel):
    """REST response for ``GET /api/search``."""

    model_config = ConfigDict(strict=True)

    query: str
    papers: list[Paper]


class JobResponse(BaseModel):
    """REST response for ``GET /api/jobs/{job_id}``."""

    model_config = ConfigDict(strict=True)

    job: Job
    paper: Paper
    extraction: Extraction | None = None
