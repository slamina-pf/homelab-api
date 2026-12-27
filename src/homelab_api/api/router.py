"""Mounts every module's router under /api/v1 (URL-07)."""

from fastapi import APIRouter

from homelab_api.modules.audit.router import router as audit_router
from homelab_api.modules.auth.router import router as sessions_router
from homelab_api.modules.events.router import router as events_router
from homelab_api.modules.files.router import router as files_router
from homelab_api.modules.health.router import router as health_router
from homelab_api.modules.shopping_lists.router import router as shopping_lists_router
from homelab_api.modules.users.router import router as users_router

api_router = APIRouter(prefix="/api/v1")

# Each module from the family-system doc gets its own package under
# homelab_api/modules/<name>/ (models, schemas, service, router) and is mounted here.
api_router.include_router(health_router)
api_router.include_router(sessions_router)
api_router.include_router(users_router)
api_router.include_router(audit_router)
api_router.include_router(files_router)
api_router.include_router(events_router)
api_router.include_router(shopping_lists_router)
