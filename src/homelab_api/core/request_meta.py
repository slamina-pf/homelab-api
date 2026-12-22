"""Where a request came from, for services that record it (audit log, sessions).

Routers take ``meta: RequestInfo`` and pass it on, so services stay HTTP-free (CODE-03).
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request


@dataclass(frozen=True)
class RequestMeta:
    """The caller's address and client, as far as the server can tell."""

    ip: str | None
    user_agent: str | None


def request_meta(request: Request) -> RequestMeta:
    """FastAPI dependency reading the client IP and ``User-Agent``.

    The IP is the TCP peer, or the ``X-Forwarded-For`` address when the peer is a
    trusted proxy (uvicorn's ``FORWARDED_ALLOW_IPS``).

    Args:
        request: The current request.

    Returns:
        The request's IP and user agent (truncated to 255 characters).
    """
    user_agent = request.headers.get("user-agent") or None
    return RequestMeta(
        ip=request.client.host if request.client else None,
        user_agent=user_agent[:255] if user_agent else None,
    )


RequestInfo = Annotated[RequestMeta, Depends(request_meta)]
