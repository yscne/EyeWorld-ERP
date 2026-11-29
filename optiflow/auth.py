"""Session-based authentication and RBAC for OptiFlow."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from .db import get_main_session
from .models import User

SESSION_COOKIE = "of_session"
SESSION_TTL = timedelta(hours=12)

ROLE_PERMS: dict[str, set[str]] = {
    "admin": {"*"},
    "manager": {"pos", "inventory", "purchasing", "crm", "reports", "hr", "transfers", "assets"},
    "accountant": {"accounting", "reports", "purchasing", "assets", "hr"},
    "hr_officer": {"hr", "reports"},
    "optometrist": {"crm", "clinic", "pos"},
    "technician": {"crm", "clinic", "inventory"},
    "cashier": {"pos", "crm"},
}


def hash_password(password: str) -> str:
    """Delegate to security.py (prehash + argon2/pbkdf2b scheme)."""
    from .security import hash_password as _secure_hash
    return _secure_hash(password)


def verify_password(password: str, stored: str) -> bool:
    """Delegate to security.py so all credentials share one scheme."""
    from .security import verify_password as _secure_verify
    return _secure_verify(password, stored)


class SessionStore:
    """In-memory signed session tokens (single-node prototype)."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}

    def create(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[token] = {
            "user_id": user.id,
            "username": user.username,
            "role": user.role,
            "exp": (datetime.now(timezone.utc) + SESSION_TTL).timestamp(),
        }
        return token

    def get(self, token: str | None) -> dict | None:
        if not token:
            return None
        sess = self._sessions.get(token)
        if not sess:
            return None
        if sess["exp"] < datetime.now(timezone.utc).timestamp():
            self._sessions.pop(token, None)
            return None
        return sess

    def drop(self, token: str | None) -> None:
        if token:
            self._sessions.pop(token, None)


store = SessionStore()


def current_user(request: Request, db=Depends(get_main_session)) -> User | None:
    sess = store.get(request.cookies.get(SESSION_COOKIE))
    if not sess:
        return None
    return db.get(User, sess["user_id"])


def require_user(user: User | None = Depends(current_user)) -> User:
    if not user or not user.active:
        raise HTTPException(status_code=307, headers={"Location": "/login"})
    return user


def has_perm(user: User, perm: str) -> bool:
    perms = ROLE_PERMS.get(user.role, set())
    if "*" in perms or perm in perms:
        return True
    # Role Access Matrix grants (System → Role Access Matrix) can open a
    # permission group the role lacks by default. Path-level revocations
    # still block the specific screen via middleware + sidebar filtering.
    try:
        from .services.access import perm_allowed
        return perm_allowed(user.role, perm)
    except Exception:
        return False


def require_perm(perm: str):
    def checker(user: User = Depends(require_user)) -> User:
        if not has_perm(user, perm):
            raise HTTPException(status_code=403, detail="forbidden")
        return user
    return checker


def login(db, username: str, password: str) -> User | None:
    from . import security as _sec
    stmt = select(User).where(User.username == username, User.active == True)  # noqa: E712
    user = db.execute(stmt).scalar_one_or_none()
    if user and _sec.legacy_verify_and_upgrade(db, user, password):
        return user
    if user and _sec.verify_password(password, user.password_hash):
        return user
    return None
