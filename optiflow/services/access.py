"""Role -> screen access rules, web-configurable.

Baseline policy comes from auth.ROLE_PERMS (static). AccessRule rows in the
DB override the baseline per (role, path): allowed=True grants, allowed=False
revokes. Admin always has everything.

Rules are cached in-process (the sidebar renders on every request); the cache
refreshes after a save (access.refresh()) and every CACHE_TTL seconds.
"""
from __future__ import annotations

import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..models import AccessRule

CACHE_TTL = 5.0
_cache: dict[str, bool] = {}
_cache_at: float = 0.0

# bootstrap import-time safety: DB may not exist yet when imported standalone


def _load() -> dict[str, bool]:
    global _cache, _cache_at
    if _cache and time.monotonic() - _cache_at < CACHE_TTL:
        return _cache
    try:
        from ..db import get_engine
        from ..models import Base
        s = Session(get_engine("main"))
        try:
            rules: dict[str, bool] = {}
            for r in s.execute(select(AccessRule)).scalars():
                rules[(r.role, r.path)] = bool(r.allowed)
            _cache = rules
            _cache_at = time.monotonic()
        finally:
            s.close()
    except Exception:
        # DB not ready (import during create_all, fresh checkout, tests) —
        # fall back to defaults only.
        _cache = {}
        _cache_at = time.monotonic()
    return _cache


def refresh() -> None:
    global _cache_at
    _cache_at = 0.0
    _cache.clear()


# screens a role's permissions would open but its work does not need: the
# doctor prescribes on tests, the optometrist records them and adds patients
ROLE_DENIED: dict[str, tuple[str, ...]] = {
    "doctor": ("/exams/new", "/clinic/quick", "/customers/new"),
}


def default_allowed(role: str, path: str) -> bool:
    """Baseline ROLE_PERMS decision for a screen path."""
    if role == "admin":
        return True
    p = (path or "/").rstrip("/") or "/"
    if p in _ADMIN_ONLY_PATHS:
        return False
    if p in ROLE_DENIED.get(role, ()):
        return False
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
    "/backorders": ("reports", "transfers"),
    "/gst": ("accounting", "reports"),
    "/petty": ("accounting", "reports"),
    "/lab/jobs": ("crm", "inventory"),
}


_PERM_HINTS: list[tuple[str, str]] = [
    ("/pos", "pos"), ("/sales", "pos"), ("/orders", "pos"), ("/quotations", "pos"),
    ("/credit-notes", "pos"), ("/advances", "pos"), ("/inventory", "inventory"),
    ("/products", "inventory"), ("/counts", "inventory"), ("/reorder", "inventory"), ("/purchasing", "purchasing"),
    ("/suppliers", "purchasing"), ("/procurement", "purchasing"),
    ("/transfers/new", "transfers"), ("/transfers", "inventory"), ("/head-office", "transfers"), ("/stock-requests", "pos"), ("/customers", "crm"), ("/visits", "crm"), ("/clinic", "clinic"), ("/prescriptions/new", "clinic"),
    ("/exams", "crm"), ("/crm", "crm"), ("/accounting", "accounting"),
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
    p = (path or "/").rstrip("/") or "/"
    for prefix, perm in _PERM_HINTS:
        if p == prefix or p.startswith(prefix + "/"):
            return perm
    return None


def allowed(role: str, path: str) -> bool:
    """Effective access decision for a role on a screen path."""
    if role == "admin":
        return True
    rules = _load()
    p = (path or "/").rstrip("/") or "/"
    hit = rules.get((role, p))
    if hit is not None:
        return hit
    return default_allowed(role, p)


def perm_allowed(role: str, perm: str) -> bool:
    """True when ANY screen of this permission group is open to the role
    (default policy or an explicit matrix grant). Used by auth.has_perm so
    router guards respect Role Access Matrix grants."""
    if role == "admin":
        return True
    perms = auth.ROLE_PERMS.get(role, set())
    if perm in perms or "*" in perms:
        return True
    return any(allowed(role, p) for p, pm in _PERM_HINTS if pm == perm)


def visible(role: str, path: str | None) -> bool:
    """Sidebar visibility = effective access. `None` paths (group headers) pass."""
    if not path:
        return True
    return allowed(role, path)


def all_rules(db: Session) -> list[AccessRule]:
    return db.execute(select(AccessRule).order_by(AccessRule.role, AccessRule.path)).scalars().all()


def set_rule(db: Session, role: str, path: str, allowed_: bool, user_id: int | None = None) -> None:
    row = db.execute(
        select(AccessRule).where(AccessRule.role == role, AccessRule.path == path)
    ).scalar_one_or_none()
    if row is None:
        row = AccessRule(role=role, path=path, allowed=allowed_, updated_by=user_id)
        db.add(row)
    else:
        row.allowed = allowed_
        row.updated_by = user_id
    db.flush()


def clear_rule(db: Session, role: str, path: str) -> None:
    row = db.execute(
        select(AccessRule).where(AccessRule.role == role, AccessRule.path == path)
    ).scalar_one_or_none()
    if row is not None:
        db.delete(row)
        db.flush()
