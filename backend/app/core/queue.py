"""Shared arq connection pool for enqueuing background jobs from the API."""

from arq import create_pool
from arq.connections import ArqRedis
from arq.connections import RedisSettings as ArqRedisSettings

from app.core.config import get_infra

_arq_pool: ArqRedis | None = None


async def get_arq() -> ArqRedis:
    global _arq_pool
    if _arq_pool is None:
        _arq_pool = await create_pool(ArqRedisSettings.from_dsn(get_infra().redis_url))
    return _arq_pool
