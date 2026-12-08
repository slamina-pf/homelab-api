from httpx import AsyncClient

from homelab_api.core.db import get_session
from homelab_api.main import app


async def test_health_ok(client: AsyncClient) -> None:
    """Needs PostgreSQL running (docker compose up -d db)."""
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"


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
