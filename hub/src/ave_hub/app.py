"""FastAPI factory and single-worker lifecycle."""

import asyncio
from contextlib import asynccontextmanager
import time
import os

import asyncpg
from fastapi import FastAPI

from qdrant_client import AsyncQdrantClient
from ave_shared.embedding import Encoder
from .knowledge_routes import router as knowledge_router
from .projection import Projection
from .auth import Rejected
from .presence import Sweeper
from .routes import error_response, router, STORAGE_ERRORS
from .settings import Settings
from .store import Store


def create_app(settings=None, *, pool=None, clock=time.time, vector_client=None, encode_query=None):
    settings = settings or Settings.from_environment()

    def setup(app, db_pool):
        app.state.store = Store(db_pool, clock=lambda: app.state.clock())
        app.state.sweeper = Sweeper(app.state.store)

    @asynccontextmanager
    async def lifespan(app):
        db_pool = pool or await asyncpg.create_pool(settings.database_dsn, min_size=0,
                                                    max_size=8, timeout=5, command_timeout=5)
        setup(app, db_pool)
        task = asyncio.create_task(app.state.sweeper.run())
        url = os.getenv("AVE_QDRANT_URL")
        client = vector_client or (AsyncQdrantClient(url=url, timeout=5, check_compatibility=False,
                                                    trust_env=False) if url else None)
        worker = None
        if client is not None:
            app.state.projection = Projection(db_pool, client, settings.owner_login)
            worker = asyncio.create_task(app.state.projection.run())
        try:
            yield
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if client is not None and vector_client is None:
                await client.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if pool is None:
                await db_pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.clock = clock
    app.state.projection = None
    app.state.encode_query = encode_query or Encoder(os.getenv('AVE_MODEL_DIR')).query
    if pool is not None:
        setup(app, pool)

    async def rejected(_, error):
        return error_response(error)

    async def unavailable(_, error):
        return error_response(Rejected(503, "unavailable"))

    app.add_exception_handler(Rejected, rejected)
    for error in STORAGE_ERRORS:
        app.add_exception_handler(error, unavailable)
    app.include_router(router)
    app.include_router(knowledge_router)
    return app
