import os
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session

from common.database import SessionLocal
from common.models import User, AuditLog
from common.roles import ROLE_ORDER

JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-change-me")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

ROLES = tuple(role.value for role in ROLE_ORDER)
PBKDF2_ITERATIONS = 200_000

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")
router = APIRouter(prefix="/auth", tags=["auth"])


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ITERATIONS)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed or not isinstance(hashed, str):
        return False
    try:
        salt, expected = hashed.split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ITERATIONS)
    return secrets.compare_digest(digest.hex(), expected)


def create_access_token(username: str, role: str, method: str | None = None) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {"sub": username, "role": role, "exp": expires}
    if method:
        payload["authentication_method"] = method
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def log_action(db: Session, username: str, action: str, detail: str = ""):
    try:
        db.add(AuditLog(username=username, action=action, detail=detail))
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"Failed to write audit log: {e}")


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        raise credentials_error

    username = payload.get("sub")
    if not username:
        raise credentials_error

    user = db.query(User).filter(User.username == username).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "ACCOUNT_NOT_FOUND", "message": "This operator account no longer exists."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    from services.account_security import block_message

    status_name = user.account_status or "active"
    if status_name == "suspended":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_SUSPENDED", "message": block_message("ACCOUNT_SUSPENDED")},
        )
    if user.is_active is False or status_name == "disabled":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_DISABLED", "message": block_message("ACCOUNT_DISABLED")},
        )
    return user


def require_role(*roles: str):
    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires one of roles: {', '.join(roles)}",
            )
        return user
    return checker


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Server-side admin gate. Account status is read from the database, not the token."""
    status_name = user.account_status or "active"
    if user.role != "admin" or user.is_active is False or status_name != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ADMIN_REQUIRED", "message": "Administrator authority is required"},
        )
    return user


def ensure_default_admin():
    """Seed a default admin account so the system is usable on first boot."""
    db = SessionLocal()
    try:
        if db.query(User).count() == 0:
            username = os.getenv("ADMIN_USERNAME", "admin")
            password = os.getenv("ADMIN_PASSWORD", "admin")
            db.add(User(
                username=username,
                hashed_password=hash_password(password),
                role="admin",
                full_name="Administrator",
                account_status="active",
                email_verified=True,
                is_active=True,
                email=os.getenv("ADMIN_EMAIL", "").strip().lower() or None,
            ))
            db.commit()
            print(f"Seeded default admin user '{username}' (change the password!)")
    except Exception as e:
        db.rollback()
        print(f"Failed to seed default admin: {e}")
    finally:
        db.close()


def ensure_configured_admin_email():
    """Attach ADMIN_EMAIL to the existing demo admin when that account has no email yet."""
    email = os.getenv("ADMIN_EMAIL", "").strip().lower()
    if not email or "@" not in email:
        return
    db = SessionLocal()
    try:
        username = os.getenv("ADMIN_USERNAME", "admin")
        user = db.query(User).filter(User.username == username).first()
        if user is None or user.email:
            return
        taken = db.query(User).filter(User.email == email).first()
        if taken is not None:
            return
        user.email = email
        user.email_verified = True
        user.email_verified_at = datetime.utcnow()
        if not user.account_status:
            user.account_status = "active"
        db.commit()
        print(f"Assigned the configured email to operator '{username}'.")
    except Exception as e:
        db.rollback()
        print(f"Failed to assign the configured admin email: {type(e).__name__}")
    finally:
        db.close()


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "viewer"


class UserOut(BaseModel):
    username: str
    role: str


@router.post("/token")
def login(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    from api.face_rate_limit import allow
    from services.account_security import (
        account_block_code,
        block_detail,
        email_otp_enabled,
        find_login_user,
        start_login_challenge,
    )

    client_host = request.client.host if request.client else "unknown"
    if not allow(f"password-login:{client_host}", limit=5, window_seconds=60):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Too many attempts. Wait a moment and try again."})

    user = find_login_user(db, form_data.username)
    if user is None:
        from services.account_deletion import deleted_identifier

        if deleted_identifier(db, form_data.username):
            log_action(db, "anonymous", "deleted_account_login_attempt", "identifier")
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "ACCOUNT_DELETED",
                    "message": "This operator account was permanently removed. Create a new account to regain access.",
                },
            )
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    if not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Incorrect username or password")

    blocked = account_block_code(user)
    if blocked:
        raise HTTPException(status_code=403, detail=block_detail(user, blocked))

    if email_otp_enabled():
        return start_login_challenge(db, user, "password")

    log_action(db, user.username, "login")
    token = create_access_token(user.username, user.role, method="password")
    return {"access_token": token, "token_type": "bearer", "role": user.role}


@router.get("/me", response_model=UserOut)
def read_me(user: User = Depends(get_current_user)):
    return UserOut(username=user.username, role=user.role)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreate,
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    if body.role not in ROLES:
        raise HTTPException(status_code=400, detail=f"Role must be one of: {', '.join(ROLES)}")
    if db.query(User).filter(User.username == body.username).first():
        raise HTTPException(status_code=409, detail="Username already exists")

    user = User(username=body.username, hashed_password=hash_password(body.password), role=body.role)
    db.add(user)
    db.commit()
    log_action(db, admin.username, "user_create", f"created {body.username} ({body.role})")
    return UserOut(username=user.username, role=user.role)


class AuditLogOut(BaseModel):
    id: int
    username: str
    action: str
    detail: str
    created_at: datetime

    class Config:
        from_attributes = True


@router.get("/users", response_model=list[UserOut])
def list_users(
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    users = db.query(User).order_by(User.username).all()
    return users


@router.get("/audit", response_model=list[AuditLogOut])
def list_audit(
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    logs = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(200).all()
    return logs


@router.delete("/audit/{log_id}")
def delete_audit_forbidden(
    log_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_action(db, user.username, "delete_denied", f"audit_log id={log_id}")
    raise HTTPException(status_code=403, detail="Audit logs cannot be altered or deleted")

