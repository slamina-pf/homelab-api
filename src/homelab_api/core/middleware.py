"""Request ID and access logging (OBS-01, OBS-02)."""

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from homelab_api.core.logging import request_id_var

logger = logging.getLogger("homelab_api.access")

REQUEST_ID_HEADER = "X-Request-ID"
# Accept a caller's ID only if it looks safe to echo into logs and headers.
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _log_request(request: Request, status: int, start: float) -> None:
    logger.info(
        "%s %s %s %.1fms user_id=%s",
        request.method,
        request.url.path,
        status,
        (time.perf_counter() - start) * 1000,
        # Set by the auth dependency once it exists (OBS-02).
        getattr(request.state, "user_id", None) or "-",
    )


def register_middleware(app: FastAPI) -> None:
    """Add request-ID propagation and one access log line per request.

    Args:
        app: The FastAPI application.
    """

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        request_id_var.set(request_id)

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Unhandled errors are answered by the 500 handler outside this middleware
            # (core/errors.py), which also sets the X-Request-ID header. Log the line here.
            _log_request(request, 500, start)
            raise

        response.headers[REQUEST_ID_HEADER] = request_id
        _log_request(request, response.status_code, start)
        return response
