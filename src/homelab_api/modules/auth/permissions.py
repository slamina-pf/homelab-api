"""The one table mapping roles to permissions (SEC-03, SEC-04).

Permissions are named ``<module>.<action>``. Routes ask for a permission with
``require_permission("users.write")``; nothing else compares roles.
"""

from homelab_api.modules.users.schemas import Role

ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.ADMIN: frozenset({"users.write"}),
    Role.ADULT: frozenset(),
    Role.CHILD: frozenset(),
    Role.GUEST: frozenset(),
}


def has_permission(role: Role, permission: str) -> bool:
    """Check whether a role grants a permission.

    Args:
        role: The caller's role.
        permission: A ``<module>.<action>`` name.

    Returns:
        True if the role has the permission.
    """
    return permission in ROLE_PERMISSIONS.get(role, frozenset())
