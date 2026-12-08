import logging
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field

from homelab_api.core.errors import (
    ConflictError,
    TooManyRequestsError,
    UnauthorizedError,
    problem_responses,
)
from homelab_api.core.logging import RequestIdFilter, request_id_var
from homelab_api.main import create_app


class ItemIn(BaseModel):
    name: str = Field(min_length=1)
    quantity: int = Field(gt=0)


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.post("/test/items")
    async def create_item(item: ItemIn) -> ItemIn:
        return item

    @app.post("/test/conflict", responses=problem_responses(404, 409))
    async def conflict() -> None:
        raise ConflictError("The shopping list is already closed.", code="LIST_ALREADY_CLOSED")

    @app.get("/test/login")
    async def login() -> None:
        raise UnauthorizedError("Token expired.")

    @app.get("/test/limited")
    async def limited() -> None:
        raise TooManyRequestsError(retry_after_seconds=30)

    @app.get("/test/paged")
    async def paged(limit: int = 50) -> dict[str, int]:
        return {"limit": limit}

    @app.get("/test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail: /etc/passwd")

    return app


@pytest.fixture
async def test_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    # raise_app_exceptions=False: let the 500 handler answer instead of re-raising.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_unknown_route_is_problem_json(test_client: AsyncClient) -> None:
    response = await test_client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 404
    assert body["title"] == "Not Found"
    assert body["code"] == "NOT_FOUND"
    assert body["instance"] == "/api/v1/does-not-exist"
    assert body["request_id"] == response.headers["x-request-id"]


async def test_validation_returns_all_errors(test_client: AsyncClient) -> None:
    response = await test_client.post("/test/items", json={"name": "", "quantity": 0})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED"
    fields = {e["field"] for e in body["errors"]}
    assert fields == {"name", "quantity"}  # body fields have no prefix (ERR-03)


async def test_query_validation_keeps_prefix(test_client: AsyncClient) -> None:
    response = await test_client.get("/test/paged", params={"limit": "many"})

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["query.limit"]


async def test_error_headers_are_sent(test_client: AsyncClient) -> None:
    unauthorized = await test_client.get("/test/login")
    assert unauthorized.status_code == 401
    assert unauthorized.headers["www-authenticate"] == "Bearer"

    limited = await test_client.get("/test/limited")
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "30"


async def test_api_error_keeps_code_and_detail(test_client: AsyncClient) -> None:
    response = await test_client.post("/test/conflict")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "LIST_ALREADY_CLOSED"
    assert body["detail"] == "The shopping list is already closed."


async def test_unexpected_error_hides_internals(test_client: AsyncClient) -> None:
    response = await test_client.get("/test/boom")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert "passwd" not in response.text
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert response.json()["request_id"]
    # The 500 handler runs outside the middleware; it must still send the header (OBS-01).
    assert response.headers["x-request-id"] == response.json()["request_id"]


async def test_request_id_is_echoed_or_generated(test_client: AsyncClient) -> None:
    echoed = await test_client.get("/api/v1/nope", headers={"X-Request-ID": "abc-123"})
    assert echoed.headers["x-request-id"] == "abc-123"

    unsafe = await test_client.get("/api/v1/nope", headers={"X-Request-ID": "bad id\n"})
    assert unsafe.headers["x-request-id"] != "bad id\n"
    assert len(unsafe.headers["x-request-id"]) == 32


def test_log_records_carry_request_id() -> None:
    record = logging.LogRecord("homelab_api.test", logging.INFO, __file__, 1, "msg", None, None)
    token = request_id_var.set("req-42")
    try:
        RequestIdFilter().filter(record)
    finally:
        request_id_var.reset(token)
    assert record.request_id == "req-42"


def test_openapi_documents_errors_as_problem_json(app: FastAPI) -> None:
    spec = app.openapi()
    problem = {"$ref": "#/components/schemas/Problem"}

    # FastAPI's automatic 422 is rewritten to the Problem schema.
    validation = spec["paths"]["/test/items"]["post"]["responses"]["422"]["content"]
    assert validation == {"application/problem+json": {"schema": problem}}
    assert "HTTPValidationError" not in spec["components"]["schemas"]

    # Errors declared with problem_responses() get the Problem schema too.
    declared = spec["paths"]["/test/conflict"]["post"]["responses"]
    for status in ("404", "409"):
        assert declared[status]["content"] == {"application/problem+json": {"schema": problem}}

    # The health 503 keeps its own body (DEV-05).
    health_503 = spec["paths"]["/api/v1/health"]["get"]["responses"]["503"]["content"]
    assert "application/json" in health_503
