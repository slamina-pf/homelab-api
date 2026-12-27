"""The live-update stream: one connection for the whole app."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import problem_responses
from homelab_api.modules.auth.deps import AUTH_ERRORS, CurrentUser
from homelab_api.modules.events import service

router = APIRouter(prefix="/events", tags=["events"])

DbSession = Annotated[AsyncSession, Depends(get_session)]

_EXAMPLE = """retry: 2000
event: ready
data: {}

event: change
data: {"id":"0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f","type":"shopping_item.checked",\
"resource_type":"shopping_lists","resource_id":"0193b5c4-7e2a-7c3d-9f10-000000000010"}

: ping

"""


@router.get(
    "",
    summary="Stream live updates",
    status_code=status.HTTP_200_OK,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "A Server-Sent Events stream that stays open.",
            "content": {"text/event-stream": {"schema": {"type": "string"}, "example": _EXAMPLE}},
        },
        **problem_responses(
            *AUTH_ERRORS, service.too_many_streams_error(), service.events_unavailable_error()
        ),
    },
)
async def stream_events(caller: CurrentUser, session: DbSession) -> StreamingResponse:
    """Stream what changes in the caller's family, as Server-Sent Events.

    Any role; each member only gets events about things they may see. Messages:

    - `ready`: connected. Load what's on screen again, since changes may have happened
      before this point.
    - `change`: `data` is JSON with `id`, `type`, `resource_type` and `resource_id`. It
      says what to load again, not the new values. It may repeat.
    - `: ping` comments every 20 seconds keep the connection open.

    The stream ends after 5 minutes, or if the server loses its Redis connection.
    Connect again then; the session is checked again. Browsers' `EventSource` does that
    after a dropped connection, but gives up after an error response (`401`, `429`,
    `503`), so create a new one after a wait. It can't send the `Authorization` header
    either: put a proxy that adds it in between. At most 20 streams per member.
    """
    return StreamingResponse(
        await service.open_stream(session, caller),
        media_type="text/event-stream",
        # X-Accel-Buffering: nginx-style proxies must pass each message on at once.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
