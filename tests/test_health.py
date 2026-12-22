from httpx import AsyncClient

from homelab_api.core.db import get_session
from homelab_api.core.redis import get_redis
from homelab_api.main import app
from homelab_api.modules.files.clients import get_object_store
from tests.conftest import BrokenObjectStore, BrokenRedis


async def test_health_ok(client: AsyncClient) -> None:
    """Needs PostgreSQL running (docker compose up -d db)."""
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["redis"] == "ok"
    assert body["storage"] == "ok"


async def test_health_reports_db_down(client: AsyncClient) -> None:
    class BrokenSession:
        async def execute(self, *_args, **_kwargs):
            raise ConnectionError("database unreachable")

    async def broken_session():
        yield BrokenSession()

    app.dependency_overrides[get_session] = broken_session
    response = await client.get("/api/v1/health")

    assert response.status_code == 503
    assert response.json()["db"] == "error"
    assert response.json()["status"] == "degraded"


async def test_health_reports_redis_down(client: AsyncClient) -> None:
    app.dependency_overrides[get_redis] = BrokenRedis
    response = await client.get("/api/v1/health")

    assert response.status_code == 503
    assert response.json()["redis"] == "error"
    assert response.json()["db"] == "ok"
    assert response.json()["status"] == "degraded"


async def test_health_reports_storage_down(client: AsyncClient) -> None:
    app.dependency_overrides[get_object_store] = BrokenObjectStore
    response = await client.get("/api/v1/health")

    assert response.status_code == 503
    assert response.json()["storage"] == "error"
    assert response.json()["db"] == "ok"
    assert response.json()["status"] == "degraded"
