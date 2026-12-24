"""Role -> screen access rules, web-configurable.

Baseline policy comes from auth.ROLE_PERMS (static). AccessRule rows in the
DB override the baseline per (role, path): allowed=True grants, allowed=False
revokes. Admin always has everything; a few cells are fixed (see `locked`).

`allowed` is the one answer to "may this role open this screen": the
middleware, the menus, the matrix page and the route guards all ask it, so a
switch on the matrix cannot say one thing while the screen does another.

Rules are cached in-process (the sidebar renders on every request); the cache
refreshes after a save (access.refresh()) and every CACHE_TTL seconds.
"""
from __future__ import annotations

import logging
import threading
import time
from contextvars import ContextVar

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..models import AccessRule

log = logging.getLogger("optiflow")

CACHE_TTL = 5.0
Rules = dict[tuple[str, str], bool]
_cache: Rules | None = None     # None: never read yet
_cache_at: float = 0.0
_round = 0                      # goes up with every save
_lock = threading.Lock()


def _read(db: Session) -> Rules:
    # oldest first: should two rows ever name the same cell, the newest wins
    return {(r.role, r.path): bool(r.allowed) for r in all_rules(db)}


def _load() -> Rules:
    global _cache, _cache_at
    if _cache is not None and time.monotonic() - _cache_at < CACHE_TTL:
        return _cache
    began = _round
    try:
        from ..db import get_engine
        with Session(get_engine("main")) as s:
            rules = _read(s)
    except Exception:
        # The table is not there yet (first start), or the database is busy.
        # Keep the rules last read: dropping them would reopen revoked screens.
        if _cache is not None:
            log.warning("access rules could not be read; keeping the last ones", exc_info=True)
        return _cache or {}
    with _lock:
        if began == _round:     # else a save came in between: these may be old
            _cache, _cache_at = rules, time.monotonic()
    return rules


def refresh() -> None:
    """Read the rules again on the next question (after a save)."""
    global _cache_at, _round
    with _lock:
        _round += 1
        _cache_at = float("-inf")


# screens a role's permissions would open but its work does not need: the
# doctor prescribes on tests, the optometrist records them and adds patients
ROLE_DENIED: dict[str, tuple[str, ...]] = {
    "doctor": ("/exams/new", "/clinic/quick", "/customers/new"),
}


# screens whose baseline is a list of roles rather than a permission group
_ROLES_FOR: dict[str, tuple[str, ...]] = {
    "/shops": ("manager", "head_office"),
    "/sync": ("manager",),
    "/reports/builder": ("manager", "accountant"),
    "/backorders": ("manager", "head_office"),
}


def norm(path: str | None) -> str:
    return (path or "/").strip().rstrip("/") or "/"


def locked(role: str, path: str) -> str:
    """Why this cell cannot be switched, or "" when it can."""
    p = norm(path)
    if p in _ADMIN_ONLY_PATHS:
        return "Administrators only"
    if p in ROLE_DENIED.get(role, ()):
        return f"Not part of the {auth.ROLE_NAMES.get(role, role)}'s work"
    return ""


def default_allowed(role: str, path: str) -> bool:
    """Baseline ROLE_PERMS decision for a screen path."""
    if role == "admin":
        return True
    p = norm(path)
    if locked(role, p):
        return False
    if p in _ROLES_FOR:
        return role in _ROLES_FOR[p]
    perms = auth.ROLE_PERMS.get(role, set())
    if "*" in perms:
        return True
    multi = _MULTI_PERM_PATHS.get(p)
    if multi:
        return any(pm in perms for pm in multi)
    perm = _perm_for_path(p)
    if perm is None:
        # No baseline hint for this screen (landing pages, help, role cards,
        # screens with their own route guards): stay permissive and let the
        # route's own guard decide — matches pre-matrix behaviour.
        return True
    return perm in perms


# Admin-only screens (route guards also enforce this; the baseline keeps the
# links out of non-admin sidebars and the matrix defaults honest).
_ADMIN_ONLY_PATHS: set[str] = {"/settings", "/tax-categories", "/access", "/portability", "/audit", "/backup", "/users", "/reports/training", "/reports/demo"}

# Screens whose route guard accepts ANY of several permissions (mirrors the
# router's own has_perm checks) — e.g. the damage register is open to
# inventory *or* accounting roles for viewing/closing.
_MULTI_PERM_PATHS: dict[str, tuple[str, ...]] = {
    "/inventory/damages": ("inventory", "accounting"),
    "/returns": ("pos", "transfers"),
    "/gst": ("accounting", "reports"),
    "/petty": ("accounting", "reports"),
    "/lab/jobs": ("crm", "inventory"),
}


# Screens whose work needs more than one permission: switched On, they bring all of it
_BRINGS: dict[str, tuple[str, ...]] = {
    "/head-office": ("transfers", "purchasing"),
    "/head-office/buy": ("transfers", "purchasing"),
}

_PERM_HINTS: list[tuple[str, str]] = [
    ("/pos", "pos"), ("/sales", "pos"), ("/orders", "pos"), ("/quotations", "pos"),
    ("/credit-notes", "pos"), ("/advances", "pos"), ("/inventory", "inventory"),
    ("/products", "inventory"), ("/counts", "inventory"), ("/reorder", "inventory"), ("/purchasing", "purchasing"),
    ("/suppliers", "purchasing"), ("/procurement", "purchasing"),
    ("/transfers/new", "transfers"), ("/transfers", "inventory"), ("/head-office", "transfers"), ("/stock-requests", "pos"), ("/customers", "crm"), ("/visits", "crm"), ("/clinic", "clinic"), ("/prescriptions/new", "clinic"),
    ("/exams", "crm"), ("/crm", "crm"), ("/customer-app", "crm"), ("/accounting", "accounting"),
    ("/expenses", "accounting"), ("/payroll", "hr"), ("/staff", "hr"),
    ("/hr", "hr"), ("/freelancers", "hr"), ("/assets", "assets"),
    ("/reports", "reports"), ("/audit", "reports"), ("/backup", "reports"),
    ("/sync", "reports"), ("/shops", "reports"), ("/settings", "reports"),
    ("/access", "reports"), ("/selftest", "reports"),
    # the books and the tax set-up
    ("/coa", "accounting"), ("/recurring", "accounting"), ("/recon", "accounting"),
    ("/taxes", "accounting"), ("/tax-settings", "accounting"), ("/pnl-detail", "accounting"),
    ("/vouchers", "accounting"), ("/franchise", "accounting"),
    ("/asset-types", "assets"), ("/calibrations", "assets"),
    ("/funnel", "reports"), ("/promotions", "reports"), ("/compliance", "reports"),
    # patients and customers
    ("/prescriptions", "crm"), ("/appointments", "crm"), ("/doctors", "crm"),
    ("/customers-duplicates", "crm"), ("/corporate", "crm"), ("/camps", "crm"),
    ("/messages", "crm"), ("/feedback", "crm"), ("/referrals", "crm"),
    ("/birthdays", "crm"), ("/subscriptions", "crm"), ("/recommendations", "crm"),
    ("/insurance", "crm"), ("/warranty", "crm"), ("/service", "crm"),
]


def _perm_for_path(path: str) -> str | None:
    """Permission-group name for a screen path, or None when the path has no
    baseline hint (landing pages, help, screens with their own guards)."""
    p = norm(path)
    for prefix, perm in _PERM_HINTS:
        if p == prefix or p.startswith(prefix + "/"):
            return perm
    return None


def allowed(role: str, path: str) -> bool:
    """Effective access decision for a role on a screen path."""
    if role == "admin":
        return True
    p = norm(path)
    if locked(role, p):
        return False
    hit = _load().get((role, p))
    if hit is not None:
        return hit
    return default_allowed(role, p)


def granted(role: str) -> list[str]:
    """Screens switched On for the role (shown in its menu as well)."""
    if role == "admin":
        return []
    return sorted(p for (r, p), on in _load().items() if on and r == role and not locked(r, p))


def require(user, path: str) -> None:
    """Route guard for a screen whose rule is the matrix itself."""
    if not allowed(user.role, path):
        raise HTTPException(403, "Your role does not have access to this screen. Ask an administrator "
                                 "to turn it on under Role Access Matrix.")


# the screen this request is on, when the matrix switched it On for the role
_on_screen: ContextVar[tuple[str, str] | None] = ContextVar("access_on_screen", default=None)


def enter(role: str, path: str) -> None:
    """Called by the middleware once it let a request through to `path`."""
    p = norm(path)
    _on_screen.set((role, p) if _load().get((role, p)) and not locked(role, p) else None)


def _opened_here(role: str, perm: str) -> bool:
    """The granted screen brings its own permission, for that screen only."""
    at = _on_screen.get()
    if not at or at[0] != role:
        return False
    if at[1] in _BRINGS:
        return perm in _BRINGS[at[1]]
    need = _MULTI_PERM_PATHS.get(at[1])
    return perm == (need[0] if need else _perm_for_path(at[1]))


def perm_allowed(role: str, perm: str) -> bool:
    """True when ANY screen of this permission group is open to the role
    (default policy or an explicit matrix grant). Used by auth.has_perm so
    router guards respect Role Access Matrix grants."""
    if role == "admin":
        return True
    perms = auth.ROLE_PERMS.get(role, set())
    if perm in perms or "*" in perms:
        return True
    return _opened_here(role, perm) or any(allowed(role, p) for p, pm in _PERM_HINTS if pm == perm)


def visible(role: str, path: str | None) -> bool:
    """Sidebar visibility = effective access. `None` paths (group headers) pass."""
    if not path:
        return True
    return allowed(role, path)


def all_rules(db: Session) -> list[AccessRule]:
    return db.execute(select(AccessRule).order_by(AccessRule.updated_at, AccessRule.id)).scalars().all()


def _rows(db: Session, role: str, path: str) -> list[AccessRule]:
    """Rows for one cell, newest last. There should be one at most, but a
    restored backup or a merge can leave two."""
    return list(db.execute(select(AccessRule).where(AccessRule.role == role, AccessRule.path == path)
                           .order_by(AccessRule.updated_at, AccessRule.id)).scalars())


def set_rule(db: Session, role: str, path: str, allowed_: bool, user_id: int | None = None) -> None:
    path = norm(path)
    *extra, row = _rows(db, role, path) or [None]
    for x in extra:
        db.delete(x)
    if row is None:
        db.add(AccessRule(role=role, path=path, allowed=allowed_, updated_by=user_id))
    else:
        row.allowed = allowed_
        row.updated_by = user_id
    db.flush()


def clear_rule(db: Session, role: str, path: str) -> None:
    for row in _rows(db, role, norm(path)):
        db.delete(row)
    db.flush()


STATES: dict[str, bool | None] = {"on": True, "off": False, "": None}   # None: the built-in default


def save(db: Session, wanted: dict[tuple[str, str], bool | None], user_id: int | None = None) -> int:
    """Set these cells, commit, and read them back. Cells not named stay as
    they are. All are saved or none; returns how many changed."""
    before = _read(db)
    changes = {cell: to for cell, to in wanted.items() if before.get(cell) != to}
    for role, path in changes:
        if why := locked(role, path):
            raise ValueError(f"{path} cannot be switched for {auth.ROLE_NAMES.get(role, role)}: {why}.")
    for (role, path), to in changes.items():
        if to is None:
            clear_rule(db, role, path)
        else:
            set_rule(db, role, path, to, user_id=user_id)
    db.commit()
    refresh()
    db.expire_all()
    after = _read(db)
    lost = [cell for cell, to in changes.items() if after.get(cell) != to]
    if lost:
        raise RuntimeError(f"access rules did not save: {lost}")
    return len(changes)
