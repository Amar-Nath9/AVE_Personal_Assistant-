"""FastAPI factory and single-worker lifecycle."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import time
import os

import asyncpg
from fastapi import FastAPI

from qdrant_client import AsyncQdrantClient
from ave_shared.embedding import Encoder
from .client_routes import router as client_router
from .approval_store import sweep as sweep_approvals
from .chat_service import ollama_tokens, warm_local_model
from .auth_routes import router as auth_router
from .alert_routes import router as alert_router
from .voice_service import worker as speech_worker
from .knowledge_routes import router as knowledge_router
from .projection import Projection
from .auth import Rejected
from ave_shared.duplex import private_media_origin
from .duplex_media import LiveMedia
from .duplex_routes import router as duplex_router
from .duplex_sessions import Sessions
from .voice_service import VOICE_SCOPES
from .telemetry import configure as configure_telemetry
from . import actor, job_worker, router as routing
from .app_mcp import Registry
from .operator_routes import router as operator_router
from .presence import Sweeper
from . import clipboard_relay, contacts_mcp, execution_gateway, messaging_mcp, operator_policy, vision_release
from .routes import error_response, router, STORAGE_ERRORS
from .settings import Settings
from .store import Store


def create_app(settings=None, *, pool=None, clock=time.time, vector_client=None, encode_query=None,
               chat_tokens=ollama_tokens, voice_worker=speech_worker, registry=None,
               propose=None, scrubber=routing.presidio, cloud_call=routing.cloud_http):
    settings = settings or Settings.from_environment()

    async def watch_rooms(app):
        async def authorize(identity):
            async with app.state.store.pool.acquire() as conn:
                await app.state.store.check_client(identity, VOICE_SCOPES, conn)

        while True:
            if app.state.duplex_sessions is None:
                try:
                    private_media_origin(settings.livekit_wss_url)
                    media = LiveMedia(app.state, settings.livekit_key_path)
                    async with asyncio.timeout(5):
                        await media.recover()
                    app.state.duplex_sessions = Sessions(app.state, media)
                except (TimeoutError, ValueError, OSError):
                    await asyncio.sleep(2)
                    continue
            try:
                await app.state.duplex_sessions.sweep(authorize)
            except STORAGE_ERRORS:
                await app.state.duplex_sessions.shutdown()
            await asyncio.sleep(2)

    def setup(app, db_pool):
        app.state.store = Store(db_pool, clock=lambda: app.state.clock())
        app.state.sweeper = Sweeper(app.state.store)

    async def approvals_loop(db_pool):
        while True:
            try:
                await sweep_approvals(db_pool)
            except STORAGE_ERRORS:
                pass
            await asyncio.sleep(1)

    @asynccontextmanager
    async def lifespan(app):
        db_pool = pool or await asyncpg.create_pool(settings.database_dsn, min_size=0,
                                                    max_size=8, timeout=5, command_timeout=5)
        configure_telemetry("ave-hub", settings.otlp_endpoint)
        setup(app, db_pool)
        room_task = asyncio.create_task(watch_rooms(app)) if settings.duplex_enabled else None
        task = asyncio.create_task(app.state.sweeper.run())
        model_warmup = (asyncio.create_task(warm_local_model(settings))
                        if settings.chat_model and chat_tokens is ollama_tokens else None)
        url = os.getenv("AVE_QDRANT_URL")
        client = vector_client or (AsyncQdrantClient(url=url, timeout=5, check_compatibility=False,
                                                    trust_env=False) if url else None)
        worker = None
        if client is not None:
            app.state.projection = Projection(db_pool, client, settings.owner_login)
            worker = asyncio.create_task(app.state.projection.run())
        approval_task = asyncio.create_task(approvals_loop(db_pool))
        job_task = asyncio.create_task(job_worker.work_forever(app.state))
        try:
            async with AsyncExitStack() as stack:
                for endpoint in app.state.operator_mcps:
                    await stack.enter_async_context(endpoint.app.router.lifespan_context(endpoint.app))
                yield
        finally:
            if model_warmup is not None:
                model_warmup.cancel()
                await asyncio.gather(model_warmup, return_exceptions=True)
            if room_task is not None:
                room_task.cancel()
                await asyncio.gather(room_task, return_exceptions=True)
                if app.state.duplex_sessions is not None:
                    await app.state.duplex_sessions.shutdown()
            approval_task.cancel()
            job_task.cancel()
            await asyncio.gather(approval_task, job_task, return_exceptions=True)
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
    app.state.duplex_sessions = None
    app.state.clock = clock
    app.state.projection = None
    app.state.chat_tokens = chat_tokens
    app.state.voice_worker = voice_worker
    app.state.voice_slot = asyncio.Lock()
    app.state.registry = registry if registry is not None else Registry.load(settings)
    app.state.propose = propose or (lambda job, facts: actor.local_proposals(settings, job, facts))
    app.state.planning_slot = asyncio.Semaphore(2)
    app.state.executor_gateway = execution_gateway.Gateway()
    app.state.clipboard_relay = clipboard_relay.Relay()
    app.state.node_registry = operator_policy.NodeRegistry.load(settings.operator_dir)
    app.state.operator_outputs = {}
    app.state.operator_executing = set()
    app.state.operator_mcps = messaging_mcp.endpoints()
    app.state.scrubber = scrubber
    app.state.cloud_call = cloud_call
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
    app.include_router(client_router)
    app.include_router(duplex_router)
    app.include_router(operator_router)
    app.include_router(execution_gateway.router)
    app.include_router(clipboard_relay.router)
    app.include_router(vision_release.router)
    app.include_router(auth_router)
    app.include_router(alert_router)
    app.include_router(contacts_mcp.router)
    app.include_router(messaging_mcp.router)
    return app
