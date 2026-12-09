from asyncio import CancelledError, create_task
from contextlib import suppress
from contextlib import asynccontextmanager
from logging import INFO, basicConfig
from pathlib import Path
from sys import stdout

import asyncpg
import structlog
from fastapi import FastAPI

from src.api.routers import dependencies
from src.api.routers.auth import router as auth_router
from src.api.routers.games import router as games_router
from src.api.routers.health import router as health_router
from src.config import settings
from src.repositories.world import WorldRepository
from src.services.world import WorldService

# Настраиваем журналирование
basicConfig(
    format="%(message)s", stream=stdout, level=INFO
)  # можно будет заменить на конкретный файл через ENV, если нужно

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)


# ----------------------------------
# Lifespan для закрытия пула
# подключений при завершении работы
# ----------------------------------
@asynccontextmanager
async def lifespan(_: FastAPI):
    dependencies.pool = await asyncpg.create_pool(settings.database_url)
    try:
        migration = Path(__file__).parent / "repositories" / "sql" / "games.sql"
        async with dependencies.pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(529108446)")
            await connection.execute(migration.read_text())
            if settings.purge_legacy_games:
                await connection.execute("DELETE FROM games WHERE generation = 0")
        worker = create_task(WorldService(WorldRepository(dependencies.pool)).run())
        try:
            yield
        finally:
            worker.cancel()
            with suppress(CancelledError):
                await worker
    finally:
        await dependencies.pool.close()
        dependencies.pool = None


# -----------------------------------------
# Создаем объект app и добавляем routers
# -----------------------------------------
app = FastAPI(title="Core API", lifespan=lifespan)

app.include_router(auth_router, prefix="/api")
app.include_router(health_router, prefix="/api")

app.include_router(games_router, prefix="/api")
