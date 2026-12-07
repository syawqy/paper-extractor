"""Runtime configuration: environment variables with sane defaults.

Every knob is read once at startup by the web app and the ARQ worker.
The same env var names are used in Docker Compose (see docker-compose.yml).
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Immutable application settings."""

    db_path: str = "data/papers.db"
    redis_url: str = "redis://localhost:6379"
    arxiv_min_interval: float = 3.0
    default_max_results: int = 10
    http_timeout: float = 30.0


def load_settings() -> Settings:
    """Build Settings from the environment (falls back to defaults)."""
    return Settings(
        db_path=os.environ.get("PAPER_DB_PATH", "data/papers.db"),
        redis_url=os.environ.get("REDIS_URL", "redis://localhost:6379"),
        arxiv_min_interval=float(os.environ.get("ARXIV_MIN_INTERVAL", "3.0")),
        default_max_results=int(os.environ.get("ARXIV_MAX_RESULTS", "10")),
        http_timeout=float(os.environ.get("HTTP_TIMEOUT", "30.0")),
    )
