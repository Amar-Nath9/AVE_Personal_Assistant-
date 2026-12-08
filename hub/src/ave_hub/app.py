"""FastAPI factory and single-worker lifecycle."""

import asyncio
from contextlib import asynccontextmanager
import time

import asyncpg
from fastapi import FastAPI

from .auth import Rejected
from .presence import Sweeper
from .routes import error_response, router, STORAGE_ERRORS
from .settings import Settings
from .store import Store


def create_app(settings=None, *, pool=None, clock=time.time):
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
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if pool is None:
                await db_pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.clock = clock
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
    return app
