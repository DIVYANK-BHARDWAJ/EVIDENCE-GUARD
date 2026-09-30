"""Operator roles. Authorization reads ``user.role``, never ``user.requested_role``."""

from __future__ import annotations

from enum import Enum

from fastapi import HTTPException


class UserRole(str, Enum):
    ADMIN = "admin"
    INVESTIGATOR = "investigator"
    ANALYST = "analyst"
    VIEWER = "viewer"


PUBLIC_REGISTRATION_ROLES = frozenset({
    UserRole.VIEWER,
    UserRole.ANALYST,
    UserRole.INVESTIGATOR,
})

# Roles an administrator may assign after the account exists, including admin.
ASSIGNED_ROLES = frozenset({
    UserRole.ADMIN,
    UserRole.INVESTIGATOR,
    UserRole.ANALYST,
    UserRole.VIEWER,
})

# Initial approval cannot create an administrator. Promotion stays on the role-change route.
APPROVAL_ROLES = PUBLIC_REGISTRATION_ROLES

ROLE_ORDER = (
    UserRole.ADMIN,
    UserRole.INVESTIGATOR,
    UserRole.ANALYST,
    UserRole.VIEWER,
)

# Short copy for signup. It follows api.permissions.ROLE_PERMISSIONS.
ROLE_SUMMARIES = {
    UserRole.VIEWER: "Search evidence, open clips, compare results, and save bookmarks.",
    UserRole.ANALYST: "Upload evidence, review observations, export clips, and use the library.",
    UserRole.INVESTIGATOR: "Analyst tools, plus evidence reindexing.",
    UserRole.ADMIN: "Approve operators, assign roles, manage cameras, and review Face ID.",
}


def role_value(role: UserRole | str) -> str:
    return role.value if isinstance(role, UserRole) else str(role)


def public_role_or_none(value: str | None) -> str | None:
    cleaned = (value or "").strip().lower()
    if cleaned in {role.value for role in PUBLIC_REGISTRATION_ROLES}:
        return cleaned
    return None


def normalize_requested_role(value: str | None, *, default: str = UserRole.VIEWER.value) -> str:
    """Accept only viewer, analyst, or investigator. Admin is never a public request."""
    cleaned = default if value is None else value.strip().lower()
    if cleaned not in {role.value for role in PUBLIC_REGISTRATION_ROLES}:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_REQUESTED_ROLE",
                "message": "Requested role must be viewer, analyst, or investigator.",
            },
        )
    return cleaned
