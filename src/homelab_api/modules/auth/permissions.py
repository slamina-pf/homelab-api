"""The one table mapping roles to permissions (SEC-03, SEC-04).

Permissions are named ``<module>.<action>``. Routes ask for a permission with
``require_permission("users.write")``; nothing else compares roles.

The table follows the roles in the design doc ("Usuarios, roles y permisos"):

- ADMIN: everything, including members, other people's sessions and the audit log.
- ADULT: every module, family finances, approving chores.
- CHILD: calendar, shopping, chores (completing, not assigning); no finances.
- GUEST: only reads the calendar, and only what is shared with them (the visibility
  rules narrow it further; a permission never widens what a row's visibility allows).

Modules that don't exist yet are listed so their permissions are agreed before they
are built; add new ones here, never in a router.
"""

from homelab_api.modules.users.schemas import Role

_GUEST = frozenset({"calendar.read"})

_CHILD = _GUEST | {
    "calendar.write",
    "shopping.read",
    "shopping.write",
    "chores.read",
    "chores.complete",
}

_ADULT = _CHILD | {
    "chores.write",
    "chores.approve",
    "finances.read",
    "finances.write",
}

_ADMIN = _ADULT | {
    "users.write",
    "sessions.manage",
    "audit.read",
}

ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.ADMIN: frozenset(_ADMIN),
    Role.ADULT: frozenset(_ADULT),
    Role.CHILD: frozenset(_CHILD),
    Role.GUEST: _GUEST,
}

ALL_PERMISSIONS: frozenset[str] = frozenset().union(*ROLE_PERMISSIONS.values())


def has_permission(role: Role, permission: str) -> bool:
    """Check whether a role grants a permission.

    Args:
        role: The caller's role.
        permission: A ``<module>.<action>`` name.

    Returns:
        True if the role has the permission.
    """
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def permissions_for(role: Role) -> list[str]:
    """List a role's permissions, sorted, for clients that hide what a role can't use.

    Args:
        role: The role.

    Returns:
        The role's permission names in alphabetical order.
    """
    return sorted(ROLE_PERMISSIONS.get(role, frozenset()))
