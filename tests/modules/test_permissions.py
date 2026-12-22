"""The role → permission table (SEC-03, SEC-04) and how clients see it."""

import pytest
from httpx import AsyncClient

from homelab_api.modules.auth.deps import require_permission
from homelab_api.modules.auth.permissions import (
    ALL_PERMISSIONS,
    has_permission,
    permissions_for,
)
from homelab_api.modules.users.models import Role
from tests.conftest import MakeUser, bearer, login

# The agreed matrix, written out in full so any change to the table is a visible diff here.
EXPECTED: dict[str, set[Role]] = {
    "users.write": {Role.ADMIN},
    "sessions.manage": {Role.ADMIN},
    "audit.read": {Role.ADMIN},
    "calendar.read": {Role.ADMIN, Role.ADULT, Role.CHILD, Role.GUEST},
    "calendar.write": {Role.ADMIN, Role.ADULT, Role.CHILD},
    "shopping.read": {Role.ADMIN, Role.ADULT, Role.CHILD},
    "shopping.write": {Role.ADMIN, Role.ADULT, Role.CHILD},
    "chores.read": {Role.ADMIN, Role.ADULT, Role.CHILD},
    "chores.complete": {Role.ADMIN, Role.ADULT, Role.CHILD},
    "chores.write": {Role.ADMIN, Role.ADULT},
    "chores.approve": {Role.ADMIN, Role.ADULT},
    "finances.read": {Role.ADMIN, Role.ADULT},
    "finances.write": {Role.ADMIN, Role.ADULT},
}


def test_table_has_exactly_the_agreed_permissions() -> None:
    assert set(EXPECTED) == ALL_PERMISSIONS


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", sorted(EXPECTED))
def test_role_permission_matrix(role: Role, permission: str) -> None:
    assert has_permission(role, permission) is (role in EXPECTED[permission])


def test_admin_has_every_permission() -> None:
    assert set(permissions_for(Role.ADMIN)) == ALL_PERMISSIONS


def test_unknown_permission_is_rejected_at_import_time() -> None:
    with pytest.raises(ValueError, match="Unknown permission"):
        require_permission("finance.write")


@pytest.mark.parametrize("role", list(Role))
async def test_me_lists_my_permissions(
    client: AsyncClient, make_user: MakeUser, role: Role
) -> None:
    account = await make_user(role)
    response = await client.get("/api/v1/users/me", headers=bearer(await login(client, account)))

    assert response.status_code == 200
    permissions = response.json()["permissions"]
    assert permissions == sorted(p for p, roles in EXPECTED.items() if role in roles)
