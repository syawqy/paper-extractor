"""ARQ queue helpers shared by the web app and the worker."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from arq.connections import RedisSettings, create_pool


@runtime_checkable
class JobQueue(Protocol):
    """The slice of an ARQ pool that the web app needs."""

    async def enqueue_job(self, function: str, *args: Any) -> Any: ...

    async def aclose(self) -> None: ...


def redis_settings_from_url(url: str) -> RedisSettings:
    """Parse a ``redis://host:port`` URL into arq's RedisSettings."""
    return RedisSettings.from_dsn(url)


async def create_queue(redis_url: str) -> JobQueue:
    """Open an ARQ pool (Redis connection) for enqueueing jobs."""
    return await create_pool(redis_settings_from_url(redis_url))
