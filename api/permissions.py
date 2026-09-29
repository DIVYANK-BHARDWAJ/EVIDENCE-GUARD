"""Explicit role permissions.

viewer ⊂ analyst ⊂ investigator and viewer ⊂ analyst ⊂ admin.
No role is granted a delete permission. ``evidence.export_original`` is never
a role default; an administrator must grant it on the user.
"""

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from api.auth import get_current_user, get_db
from common.models import User, UserPermissionGrant

VIEWER_PERMISSIONS = frozenset({
    "evidence.search",
    "evidence.view",
    "evidence.compare",
    "evidence.bookmark",
})

ANALYST_PERMISSIONS = VIEWER_PERMISSIONS | frozenset({
    "observation.create",
    "observation.review",
    "case.note.create",
    "evidence.export_clip",
    "evidence.upload",
    "evidence.library",
    "report.generate",
    "report.download",
})

INVESTIGATOR_PERMISSIONS = ANALYST_PERMISSIONS | frozenset({
    "evidence.reindex",
})

ADMIN_PERMISSIONS = INVESTIGATOR_PERMISSIONS | frozenset({
    "user.manage",
    "audit.view",
    "scope.manage",
    "system.configure",
})

ROLE_PERMISSIONS = {
    "viewer": VIEWER_PERMISSIONS,
    "analyst": ANALYST_PERMISSIONS,
    "investigator": INVESTIGATOR_PERMISSIONS,
    "admin": ADMIN_PERMISSIONS,
}

# Only this permission may be granted outside a role. Delete is never grantable.
GRANTABLE_PERMISSIONS = frozenset({"evidence.export_original"})

assert VIEWER_PERMISSIONS < ANALYST_PERMISSIONS
assert ANALYST_PERMISSIONS < INVESTIGATOR_PERMISSIONS
assert ANALYST_PERMISSIONS < ADMIN_PERMISSIONS
assert "evidence.export_original" not in ANALYST_PERMISSIONS
assert all("delete" not in permission for permission in ANALYST_PERMISSIONS)


def user_has_permission(db: Session, user: User, permission: str) -> bool:
    if "delete" in permission:
        return False
    if permission in ROLE_PERMISSIONS.get(user.role, frozenset()):
        return True
    if permission not in GRANTABLE_PERMISSIONS:
        return False
    grant = (
        db.query(UserPermissionGrant)
        .filter(
            UserPermissionGrant.username == user.username,
            UserPermissionGrant.permission == permission,
        )
        .first()
    )
    return grant is not None


def require_permission(permission: str):
    def checker(
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not user_has_permission(db, user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission}",
            )
        return user

    return checker
