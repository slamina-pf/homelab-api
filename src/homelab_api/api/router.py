"""Mounts every module's router under /api/v1 (URL-07)."""

from fastapi import APIRouter

from homelab_api.modules.health.router import router as health_router

api_router = APIRouter(prefix="/api/v1")

# Each module from the family-system doc gets its own package under
# homelab_api/modules/<name>/ (models, schemas, service, router) and is mounted here.
api_router.include_router(health_router)
