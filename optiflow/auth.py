"""Session-based authentication and RBAC for OptiFlow."""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, select

from .db import get_main_session, session_scope
from .models import User, UserSession

SESSION_COOKIE = "of_session"
SESSION_TTL = timedelta(hours=12)

ROLE_PERMS: dict[str, set[str]] = {
    "admin": {"*"},
    # buying and moving stock between shops is the head office's job; a branch
    # asks for stock (Stock Requests). The Role Access Matrix can grant it back.
    "manager": {"pos", "inventory", "crm", "reports", "hr", "assets"},
    "head_office": {"inventory", "purchasing", "transfers"},
    "accountant": {"accounting", "reports", "purchasing", "assets", "hr"},
    "hr_officer": {"hr", "reports"},
    "optometrist": {"crm", "clinic", "pos"},
    "doctor": {"crm", "clinic"},
    "technician": {"crm", "clinic", "inventory"},
    "cashier": {"pos", "crm"},
}

# how each role is named on screen
ROLE_NAMES: dict[str, str] = {
    "admin": "Administrator", "head_office": "Head Office", "manager": "Branch Manager",
    "accountant": "Accountant", "hr_officer": "HR / Payroll Officer",
    "optometrist": "Optometrist", "technician": "Optical Technician", "cashier": "Cashier",
    "doctor": "Doctor",
}

# the first screen after signing in, when it is not the dashboard
HOME: dict[str, str] = {"doctor": "/exams", "head_office": "/head-office"}


def home_for(user) -> str:
    """First screen after signing in: the role's usual one, or the first in its
    menu that it may open when the Role Access Matrix closed that one."""
    role = getattr(user, "role", "")
    home = HOME.get(role, "/dashboard")
    from .services import access
    if access.allowed(role, home):
        return home
    from .templates_ctx import menu
    return next((it["path"] for g in menu(role) for it in g["items"] if access.allowed(role, it["path"])), "/help")


def hash_password(password: str) -> str:
    """Delegate to security.py (prehash + argon2/pbkdf2b scheme)."""
    from .security import hash_password as _secure_hash
    return _secure_hash(password)


def verify_password(password: str, stored: str) -> bool:
    """Delegate to security.py so all credentials share one scheme."""
    from .security import verify_password as _secure_verify
    return _secure_verify(password, stored)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SessionStore:
    """SQLite-backed session tokens so logins survive restarts and multi-worker setups."""

    def create(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        now_ts = datetime.now(timezone.utc).timestamp()
        exp = now_ts + SESSION_TTL.total_seconds()
        th = _token_hash(token)
        with session_scope("main") as db:
            db.execute(delete(UserSession).where(UserSession.expires_at < now_ts))
            db.add(UserSession(
                token_hash=th,
                user_id=user.id,
                username=user.username,
                role=user.role,
                expires_at=exp,
            ))
        return token

    def get(self, token: str | None) -> dict | None:
        if not token:
            return None
        th = _token_hash(token)
        now_ts = datetime.now(timezone.utc).timestamp()
        with session_scope("main") as db:
            row = db.get(UserSession, th)
            if not row:
                return None
            if row.expires_at < now_ts:
                db.delete(row)
                return None
            return {
                "user_id": row.user_id,
                "username": row.username,
                "role": row.role,
                "exp": row.expires_at,
            }

    def drop(self, token: str | None) -> None:
        if not token:
            return
        th = _token_hash(token)
        with session_scope("main") as db:
            db.execute(delete(UserSession).where(UserSession.token_hash == th))

    def drop_user(self, user_id: int) -> None:
        with session_scope("main") as db:
            db.execute(delete(UserSession).where(UserSession.user_id == user_id))


store = SessionStore()


def current_user(request: Request, db=Depends(get_main_session)) -> User | None:
    sess = store.get(request.cookies.get(SESSION_COOKIE))
    if not sess:
        return None
    return db.get(User, sess["user_id"])


def require_user(request: Request, user: User | None = Depends(current_user),
                 db=Depends(get_main_session)) -> User:
    if not user or not user.active:
        raise HTTPException(status_code=307, headers={"Location": "/login"})
    # an account tied to one shop sees, opens and changes only that shop's records
    from .services import shop_scope
    if not shop_scope.may_open(user, request):
        raise HTTPException(403, "This belongs to another shop. Your account works in its own shop only.")
    shop_scope.limit(db, user, request)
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
        logging.getLogger("optiflow").exception("could not check the access of role %s", user.role)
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
    from .services import node, replicate
    if node.is_shop():
        # an old-style password is upgraded on this computer only; the main computer does its own
        with replicate.local_upkeep():
            if user and _sec.legacy_verify_and_upgrade(db, user, password):
                return user
    elif user and _sec.legacy_verify_and_upgrade(db, user, password):
        return user
    if user and _sec.verify_password(password, user.password_hash):
        return user
    return None
