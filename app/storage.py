"""SQLite persistence for papers, jobs and extractions (aiosqlite).

Why SQLite: this is a single-node portfolio service. One file, zero
operations, and the web and worker processes share it safely through WAL
mode + busy_timeout. Swapping in Postgres later means rewriting only this
module — nothing above it knows about SQL.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from .schemas import Extraction, Job, JobStatusValue, Paper

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    arxiv_id      TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    authors_json  TEXT NOT NULL,
    published     TEXT NOT NULL,
    abs_url       TEXT NOT NULL,
    pdf_url       TEXT NOT NULL,
    first_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    arxiv_id   TEXT NOT NULL REFERENCES papers(arxiv_id),
    status     TEXT NOT NULL,
    error      TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_arxiv_id ON jobs(arxiv_id);
CREATE TABLE IF NOT EXISTS extractions (
    job_id      INTEGER PRIMARY KEY REFERENCES jobs(id),
    pdf_title   TEXT,
    pdf_author  TEXT,
    page_count  INTEGER NOT NULL,
    word_count  INTEGER NOT NULL,
    text        TEXT NOT NULL
);
"""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_paper(row: Sequence[Any]) -> Paper:
    return Paper(
        arxiv_id=row[0],
        title=row[1],
        authors=json.loads(row[2]),
        published=datetime.fromisoformat(row[3]),
        abs_url=row[4],
        pdf_url=row[5],
    )


def _row_to_job(row: Sequence[Any]) -> Job:
    return Job(
        id=row[0],
        arxiv_id=row[1],
        status=row[2],
        error=row[3],
        created_at=datetime.fromisoformat(row[4]),
        updated_at=datetime.fromisoformat(row[5]),
    )


class Storage:
    """Async repository over one SQLite file.

    Call :meth:`connect` once per process; the connection stays open for
    the lifetime of the process.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    @classmethod
    async def connect(cls, path: str) -> Storage:
        storage = cls(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path)
        conn.row_factory = sqlite3.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.executescript(_SCHEMA)
        await conn.commit()
        storage._conn = conn
        return storage

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Storage is not connected")
        return self._conn

    # -- papers ---------------------------------------------------------

    async def upsert_papers(self, papers: Iterable[Paper]) -> None:
        rows = [
            (
                paper.arxiv_id,
                paper.title,
                json.dumps(paper.authors),
                paper.published.isoformat(),
                paper.abs_url,
                paper.pdf_url,
                _utcnow(),
            )
            for paper in papers
        ]
        if not rows:
            return
        await self.conn.executemany(
            """
            INSERT INTO papers
                (arxiv_id, title, authors_json, published, abs_url, pdf_url, first_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(arxiv_id) DO UPDATE SET
                title = excluded.title,
                authors_json = excluded.authors_json,
                published = excluded.published,
                abs_url = excluded.abs_url,
                pdf_url = excluded.pdf_url
            """,
            rows,
        )
        await self.conn.commit()

    async def get_paper(self, arxiv_id: str) -> Paper | None:
        cursor = await self.conn.execute(
            "SELECT arxiv_id, title, authors_json, published, abs_url, pdf_url"
            " FROM papers WHERE arxiv_id = ?",
            (arxiv_id,),
        )
        row = await cursor.fetchone()
        return _row_to_paper(row) if row is not None else None

    # -- jobs -----------------------------------------------------------

    async def create_job(self, arxiv_id: str) -> Job:
        now = _utcnow()
        cursor = await self.conn.execute(
            "INSERT INTO jobs (arxiv_id, status, error, created_at, updated_at)"
            " VALUES (?, 'pending', NULL, ?, ?)",
            (arxiv_id, now, now),
        )
        await self.conn.commit()
        assert cursor.lastrowid is not None
        return Job(
            id=cursor.lastrowid,
            arxiv_id=arxiv_id,
            status="pending",
            error=None,
            created_at=datetime.fromisoformat(now),
            updated_at=datetime.fromisoformat(now),
        )

    async def get_job(self, job_id: int) -> Job | None:
        cursor = await self.conn.execute(
            "SELECT id, arxiv_id, status, error, created_at, updated_at FROM jobs WHERE id = ?",
            (job_id,),
        )
        row = await cursor.fetchone()
        return _row_to_job(row) if row is not None else None

    async def get_job_with_paper(self, job_id: int) -> tuple[Job, Paper] | None:
        cursor = await self.conn.execute(
            """
            SELECT j.id, j.arxiv_id, j.status, j.error, j.created_at, j.updated_at,
                   p.arxiv_id, p.title, p.authors_json, p.published, p.abs_url, p.pdf_url
            FROM jobs j JOIN papers p ON p.arxiv_id = j.arxiv_id
            WHERE j.id = ?
            """,
            (job_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return _row_to_job(row[:6]), _row_to_paper(row[6:])

    async def set_job_status(
        self, job_id: int, status: JobStatusValue, error: str | None = None
    ) -> None:
        await self.conn.execute(
            "UPDATE jobs SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, _utcnow(), job_id),
        )
        await self.conn.commit()

    async def list_jobs_with_paper(self, limit: int = 20) -> list[tuple[Job, Paper]]:
        cursor = await self.conn.execute(
            """
            SELECT j.id, j.arxiv_id, j.status, j.error, j.created_at, j.updated_at,
                   p.arxiv_id, p.title, p.authors_json, p.published, p.abs_url, p.pdf_url
            FROM jobs j JOIN papers p ON p.arxiv_id = j.arxiv_id
            ORDER BY j.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = await cursor.fetchall()
        return [(_row_to_job(row[:6]), _row_to_paper(row[6:])) for row in rows]

    # -- extractions -----------------------------------------------------

    async def save_extraction(self, job_id: int, extraction: Extraction) -> None:
        await self.conn.execute(
            """
            INSERT INTO extractions (job_id, pdf_title, pdf_author, page_count, word_count, text)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                pdf_title = excluded.pdf_title,
                pdf_author = excluded.pdf_author,
                page_count = excluded.page_count,
                word_count = excluded.word_count,
                text = excluded.text
            """,
            (
                job_id,
                extraction.title,
                extraction.author,
                extraction.page_count,
                extraction.word_count,
                extraction.text,
            ),
        )
        await self.conn.commit()

    async def get_extraction(self, job_id: int) -> Extraction | None:
        cursor = await self.conn.execute(
            "SELECT pdf_title, pdf_author, page_count, word_count, text"
            " FROM extractions WHERE job_id = ?",
            (job_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return Extraction(
            title=row[0],
            author=row[1],
            page_count=row[2],
            word_count=row[3],
            text=row[4],
        )
