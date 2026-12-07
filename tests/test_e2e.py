"""End-to-end flow against the deployed web app over its public URL.

Mirrors what a browser user does: open the dashboard, search arXiv, extract a
PDF in the background worker, then download the structured result.
Run with ``make e2e``.
"""

from __future__ import annotations

import os
import time

import httpx
import pytest

BASE = (os.environ.get("E2E_BASE_URL") or "").rstrip("/")

pytestmark = pytest.mark.skipif(not BASE, reason="set E2E_BASE_URL (make e2e)")

CLIENT = httpx.Client(base_url=BASE, timeout=60, follow_redirects=True)


def test_dashboard_serves_ui() -> None:
    r = CLIENT.get("/")
    assert r.status_code == 200
    assert "Paper Extractor" in r.text


def test_search_page_renders_results() -> None:
    r = CLIENT.get("/search", params={"q": "distributed systems"})
    assert r.status_code == 200
    assert "papers for" in r.text


def test_search_extract_download_flow() -> None:
    r = CLIENT.get("/api/search", params={"q": "distributed systems"})
    assert r.status_code == 200
    papers = r.json()["papers"]
    assert papers, "arXiv returned no papers"
    arxiv_id = papers[0]["arxiv_id"]

    r = CLIENT.post(f"/api/papers/{arxiv_id}/extract")
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]

    deadline = time.monotonic() + 120
    status = ""
    while time.monotonic() < deadline:
        job = CLIENT.get(f"/api/jobs/{job_id}").json()["job"]
        status = job["status"]
        if status in ("done", "failed"):
            break
        time.sleep(2)
    assert status == "done", f"job stuck at {status}"

    dl = CLIENT.get(f"/jobs/{job_id}/download.json")
    assert dl.status_code == 200
    payload = dl.json()
    assert payload.get("extraction"), "download missing extraction"