"""Application factory: builds the FastAPI app and wires shared behaviour."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib.metadata import version

from fastapi import FastAPI
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from homelab_api.api.router import api_router
from homelab_api.core import redis
from homelab_api.core.config import get_settings
from homelab_api.core.db import engine
from homelab_api.core.errors import install_problem_openapi, register_error_handlers
from homelab_api.core.logging import configure_logging
from homelab_api.core.middleware import register_middleware
from homelab_api.modules.events import service as events_service
from homelab_api.modules.files import clients as files_clients


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Run the event relay, and release every connection on shutdown."""
    relay = asyncio.create_task(events_service.run_relay())
    yield
    relay.cancel()
    with suppress(asyncio.CancelledError):
        await relay
    await engine.dispose()
    await redis.close()
    await files_clients.close()


def create_app() -> FastAPI:
    """Build the application.

    Returns:
        The configured FastAPI app, with error handlers, middleware and routes.
    """
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version=version("homelab-api"),
        description="Single API for the family system. Conventions: docs/api-conventions.md.",
        lifespan=lifespan,
    )
    register_error_handlers(app)
    install_problem_openapi(app)
    register_middleware(app)
    # Outermost, so the request-ID middleware, logs and rate limits all see the real
    # client IP. Done here rather than with uvicorn's --proxy-headers flag so it is
    # configured through Settings (CODE-06) and covered by tests.
    app.add_middleware(
        ProxyHeadersMiddleware,
        trusted_hosts=[h.strip() for h in settings.forwarded_allow_ips.split(",") if h.strip()],
    )
    app.include_router(api_router)
    return app


app = create_app()
