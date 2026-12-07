# Paper Extractor

Search arXiv for a research topic, queue PDF extraction jobs onto a
background worker, watch the status flip `PENDING → PROCESSING → DONE`,
and download structured **JSON / CSV** results.

![Demo](docs/demo.gif)

**Live demo:** [https://papers.syawqy.my.id](https://papers.syawqy.my.id)

Built with **FastAPI + Pydantic v2 (strict) + httpx**, an **ARQ + Redis**
worker pipeline, **pypdf** for extraction, **SQLite (WAL)** for durable
results, and a **Jinja2 + HTMX** UI with no build step and no CDN
dependency (htmx is vendored).

---

## What & why

Reading research papers means bouncing between search, PDF downloads and
note-taking. This service automates the mechanical parts:

1. **Search** — type a topic (e.g. `distributed systems`); the app queries
   the live arXiv API (`https://export.arxiv.org/api/query`) and stores the
   returned papers (title, authors, published date, abs link, PDF link).
2. **Extract** — hit **Extract PDF** on any paper; the web app inserts a
   job and enqueues it on Redis. An ARQ worker downloads the PDF, extracts
   its text and document metadata with pypdf, and stores the result.
3. **Watch & download** — the UI polls the job status every 2 s (HTMX) and
   renders the result panel as soon as the job is `DONE`. One click
   downloads the full extraction as JSON or CSV.

The whole I/O chain (arXiv search, PDF download, status polling) is async,
so one uvicorn worker handles searches, polling and downloads concurrently.

## Features

- **Live arXiv search** via `httpx.AsyncClient`, parsed from Atom XML with
  the standard library (`xml.etree`), validated through strict Pydantic v2
  models. Version suffixes are stripped (`1706.03762v7` → `1706.03762`),
  wrapped titles are whitespace-normalised, legacy ids (`cs/0112017`) are
  handled.
- **Polite client** — a minimum interval between arXiv requests (default
  3 s, arXiv's own guidance) plus retries with exponential backoff on
  429/5xx. The clock and sleeper are injectable, so tests run instantly.
- **Background extraction** — ARQ worker on Redis moves jobs
  `pending → processing → done/failed`; failures keep their error message
  and the UI shows a retry-friendly card.
- **Self-refreshing UI** — Jinja2 + HTMX (vendored `htmx.min.js`): search
  box, result list with Extract buttons, status widget that polls every
  2 s and stops polling by itself when the job reaches a terminal status.
  Progressive enhancement: every interaction also works as a plain
  form POST/GET without JavaScript.
- **REST API** — `/api/search`, `/api/papers/{id}/extract`,
  `/api/jobs/{id}` plus JSON/CSV downloads; OpenAPI docs at `/docs` come
  free with FastAPI.
- **Strict typing** — `mypy --strict` clean across `app/` and `tests/`;
  `ruff` lint + format check clean.

## Architecture

```mermaid
flowchart LR
    U[Browser<br/>Jinja2 + HTMX] -->|search / extract / poll| W[FastAPI web<br/>port 8824]
    W -->|search_query + PDF fetch<br/>httpx async| A[arXiv API]
    W -->|enqueue extract_pdf_job| R[(Redis<br/>ARQ queue)]
    W <-->|papers, jobs,<br/>extractions| S[(SQLite WAL<br/>shared file)]
    K[ARQ worker] -->|pop job| R
    K -->|download PDF| A
    K -->|pypdf extract<br/>write result| S
```

- **Web** owns the HTTP surface: search, job creation, status polling,
  downloads. It also writes `pending` jobs and enqueues them on Redis.
- **Worker** (ARQ) pops jobs, downloads the PDF through the same
  rate-limited client, extracts text + metadata with pypdf, and writes the
  result back to SQLite.
- **SQLite** is the durable store for both processes (WAL mode +
  busy_timeout makes the shared file safe); **Redis** is the ephemeral
  queue. See Technical Decisions below.

## Quick start

```bash
git clone https://github.com/syawqy/paper-extractor.git
cd paper-extractor
make up                 # docker compose up --build -d  (web + worker + redis)
open http://localhost:8824
```

`make up` builds the `python:3.12-slim` image, starts Redis, the ARQ
worker and the web app; the web port is published on `127.0.0.1:8824`.
SQLite lives in the shared `papers-data` volume, so results survive
restarts.

### Running without Docker

```bash
make venv               # python3 -m venv .venv + pip install -e ".[dev]"
make test               # pytest (unit + integration)
make check              # ruff check + ruff format --check + mypy
redis-server --daemonize yes        # any reachable Redis works
.venv/bin/arq app.worker.WorkerSettings &   # background worker
make run                # uvicorn on :8824
```

## Tests

```bash
make test
```

The suite mixes hermetic tests and one real-network test:

- **respx** mocks the arXiv API (search fixtures, 429/5xx retry cases,
  malformed XML, PDF fetch).
- **Pydantic schema tests** — strict mode, frozen models, literal statuses,
  JSON round-trips.
- **Extraction tests** — tiny PDFs are built byte-by-byte in the test
  helper (deterministic, no binary fixture, no extra PDF library) and run
  through pypdf.
- **Storage tests** — paper upserts, job lifecycle, extractions.
- **Worker tests** — `run_extraction` success/failure paths and the ARQ
  entry point.
- **API tests** — httpx `AsyncClient` over `ASGITransport`: pages, HTMX
  fragments, enqueue behaviour, downloads, OpenAPI.
- **One integration test** hits the **real arXiv API** (search + PDF
  download) — the VPS has outbound internet, so it stays real.

```text
$ make test
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e ".[dev]"
..................................................                       [100%]
50 passed in 4.67s

$ make check
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e ".[dev]"
.venv/bin/python -m ruff check .
All checks passed!
.venv/bin/python -m ruff format --check .
20 files already formatted
.venv/bin/python -m mypy
Success: no issues found in 19 source files
```

## Configuration

| Env var | Default | Meaning |
| --- | --- | --- |
| `PAPER_DB_PATH` | `data/papers.db` | SQLite file (shared by web + worker) |
| `REDIS_URL` | `redis://localhost:6379` | ARQ queue / Redis DSN |
| `ARXIV_MIN_INTERVAL` | `3.0` | Politeness interval between arXiv requests (s) |
| `ARXIV_MAX_RESULTS` | `10` | Default search page size |
| `HTTP_TIMEOUT` | `30.0` | Outbound request timeout (s) |

## API overview

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Server-rendered UI (search + recent jobs) |
| `GET` | `/search?q=&max_results=` | HTMX results fragment |
| `POST` | `/papers/{arxiv_id}/extract` | Create + enqueue a job (HTMX fragment, or JSON `201`) |
| `GET` | `/jobs/{job_id}/status` | Self-refreshing job widget (poll every 2 s) |
| `GET` | `/jobs/{job_id}/download.json` | Full extraction result as JSON |
| `GET` | `/jobs/{job_id}/download.csv` | Flat CSV row (metadata + full text) |
| `GET` | `/api/search?q=&max_results=` | JSON search |
| `POST` | `/api/papers/{arxiv_id}/extract` | JSON job creation |
| `GET` | `/api/jobs/{job_id}` | JSON job + paper + extraction |
| `GET` | `/healthz` | Liveness probe |
| `GET` | `/docs` | OpenAPI docs (free with FastAPI) |

## Technical decisions

**FastAPI + httpx end-to-end async.** Every external interaction (arXiv
search, PDF download) is I/O-bound, so the whole chain runs on one event
loop — no thread pools, no sync worker bridges. FastAPI gives free
OpenAPI docs and a clean split between HTML fragments and REST JSON.

**Pydantic v2 `strict=True` + frozen models.** Values are validated once
at the boundary (Atom parsing → `Paper`, pypdf → `Extraction`, SQLite rows
→ `Job`) and then immutable. No implicit coercion means a bug surfaces as
a `ValidationError` at the edge instead of a wrong type three layers down.

**ARQ + Redis instead of Celery.** ARQ is async-native (one event loop,
no separate sync runtime), tiny, and Redis is already in the stack as the
queue. Celery would add a second process model and a heavier broker
protocol for zero gain at this scale. `max_tries = 3` gives transient
arXiv/PDF failures one automatic retry; the job still ends in `failed`
with the error message if all attempts fail.

**SQLite (WAL) for results, Redis for the queue.** This is a single-node
service: one SQLite file is durable, inspectable (`sqlite3 data/papers.db`)
and zero-ops, while Redis holds only the ephemeral job queue. Web and
worker share the file safely through WAL mode + `busy_timeout=5000`.
Moving to Postgres later means rewriting only `app/storage.py` — nothing
above it knows about SQL.

**pypdf instead of pymupdf.** Pure Python, no native dependencies (keeps
the `3.12-slim` image small and the build fast), and it covers exactly
what's needed: per-page text and the document information dictionary
(`/Title`, `/Author`). A page that fails extraction degrades to empty
text instead of sinking the job.

**Injectable clock/sleep for the rate limiter.** arXiv asks for ~3 s
between requests. `RateLimiter` and the retry backoff take `clock`/`sleep`
callables, so the tests use a `FakeClock` and assert exact sleep amounts
— the politeness logic is verified without a single real second.

**Jinja2 + HTMX with vendored htmx.min.js.** No build step, no CDN at
runtime (the file is served from `/static`), and progressive enhancement:
the search form is a real `GET` form and Extract is a real `POST`, so the
UI works with JavaScript disabled. The status widget polls itself
(`hx-trigger="every 2s"`); when the server returns a terminal-status
fragment without the polling attributes, polling stops by itself.

**Hand-rolled PDFs in tests.** `tests/helpers.py` builds minimal valid
PDFs (content streams + Info dict + xref) byte by byte — deterministic
fixtures with no binary file to maintain and no extra PDF library.

**respx at the transport level.** Mocking httpx's transport means the app
code is untouched by tests: the same `ArxivClient` runs against fixtures
in unit tests and against the live API in the integration test.

**ruff + mypy strict.** One tool for linting and formatting
(`ruff check` + `ruff format --check`), and `mypy --strict` over `app/`
and `tests/` — the type safety the strict Pydantic schemas start with is
enforced across the whole codebase.

## License

[MIT](LICENSE) © 2026 syawqy
## E2E against the live deployment

`make e2e` replays the real user flow against the deployed web app at
<https://papers.syawqy.my.id> (override with `E2E_BASE_URL`): open the
dashboard, search arXiv, enqueue a PDF extraction, poll the background worker
until `done`, then download the structured JSON. Skipped when the variable is
unset, so `make test` stays fully offline.

```text
$ make e2e
tests/test_e2e.py::test_dashboard_serves_ui PASSED
tests/test_e2e.py::test_search_page_renders_results PASSED
tests/test_e2e.py::test_search_extract_download_flow PASSED
3 passed in 5.10s
```
