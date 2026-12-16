"""User administration — admin only. Secure credential lifecycle."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Shop, User
from ..security import (PasswordPolicyError, hash_password,
                        legacy_verify_and_upgrade, prehash, validate_password)
from ..web import render, redirect, bind

router = APIRouter()

ROLES = list(auth.ROLE_NAMES.items())

# roles that cannot be kept to one shop, and why
ALL_SHOPS = {
    "head_office": "The head office works for every shop: leave it on all shops.",
    "admin": "An administrator runs every shop and sets up the accounts. "
             "For someone in charge of one shop, use the Branch Manager role.",
}


def _require_admin(user=Depends(auth.require_user)) -> object:
    if user.role != "admin":
        raise HTTPException(403, "Only administrators can manage user accounts")
    return user


def _shop_scope(db: Session, raw) -> int | None:
    """Shop id from a form; blank or "all" means all shops."""
    raw = str(raw or "").strip()
    if raw in ("", "all"):
        return None
    shop = db.get(Shop, int(raw)) if raw.isascii() and raw.isdigit() else None
    if not shop or not shop.active:
        raise HTTPException(400, "Pick an active shop, or all shops")
    return shop.id


# ------------------------------------------------------------------ self-test
_SELFTEST_STATE: dict = {}  # last report + running flag (per process)


@router.get("/selftest")
def selftest_page(request: Request, user=Depends(_require_admin)):
    from ..services.selftest import last_report
    report = _SELFTEST_STATE.get("report") or last_report()
    return render(request, "selftest.html", {
        "user": user, "report": report,
        "running": _SELFTEST_STATE.get("running", False),
        "page_title": "Use-Case Self-Test"})


@router.post("/selftest")
def selftest_run(request: Request, user=Depends(_require_admin)):
    import os, sqlite3, tempfile, time
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ..db import get_engine
    from ..services import selftest
    if _SELFTEST_STATE.get("running"):
        return redirect("/selftest")
    _SELFTEST_STATE["running"] = True
    try:
        t0 = time.monotonic()
        src_path = get_engine("main").url.database
        with tempfile.TemporaryDirectory(prefix="optiflow_selftest_") as td:
            tmp_db = os.path.join(td, "sandbox.db")
            src_conn = sqlite3.connect(src_path)
            dst_conn = sqlite3.connect(tmp_db)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            eng = create_engine(f"sqlite:///{tmp_db}", connect_args={"check_same_thread": False})
            SandboxSession = sessionmaker(bind=eng, autoflush=False, autocommit=False)
            try:
                with SandboxSession() as sdb:
                    rep = selftest.run_all(sdb, user_id=user.id)
                    sdb.commit()
            finally:
                eng.dispose()
        rep.duration_s = round(time.monotonic() - t0, 1)
        from datetime import datetime as _dt
        rep.finished_at = _dt.utcnow()
        selftest.set_last_report(rep)
        _SELFTEST_STATE["report"] = rep
    finally:
        _SELFTEST_STATE["running"] = False
    return redirect("/selftest")


@router.get("/users")
def users_page(request: Request, user=Depends(_require_admin),
               db: Session = Depends(get_main_session)):
    rows = db.execute(select(User).order_by(User.username)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    return render(request, "users.html", {
        "user": user, "rows": rows, "shops": shops,
        "roles": ROLES, "all_shop_roles": list(ALL_SHOPS), "role_names": dict(ROLES), "page_title": "User Accounts", "error": "",
    })


@router.post("/users")
async def user_create(request: Request, user=Depends(_require_admin),
                      db: Session = Depends(get_main_session)):
    form = await request.form()
    username = str(form.get("username", "")).strip().lower()
    full_name = str(form.get("full_name", "")).strip()
    role = str(form.get("role", "cashier"))
    password = str(form.get("password", ""))
    shop_id = _shop_scope(db, form.get("shop_id"))
    error = ""
    if not username or not username.replace(".", "").replace("_", "").isalnum():
        error = "Username: letters/digits/._ only"
    elif db.execute(select(User.id).where(User.username == username)
                    ).scalar_one_or_none():
        error = "Username already exists"
    elif role not in {r for r, _ in ROLES}:
        error = "Invalid role"
    elif role in ALL_SHOPS and shop_id:
        error = ALL_SHOPS[role]
    else:
        try:
            validate_password(password)
        except PasswordPolicyError as e:
            error = str(e)
    if error:
        rows = db.execute(select(User).order_by(User.username)).scalars().all()
        shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
        return render(request, "users.html", {
            "user": user, "rows": rows, "shops": shops, "roles": ROLES, "all_shop_roles": list(ALL_SHOPS), "role_names": dict(ROLES),
            "page_title": "User Accounts", "error": error})
    u = User(username=username, full_name=full_name, role=role,
             shop_id=shop_id,
             password_hash=hash_password(password), active=True,
             must_change_password=False)
    db.add(u)
    db.commit()
    return redirect("/users")


@router.post("/users/{uid}/shop")
async def user_shop(uid: int, request: Request, user=Depends(_require_admin),
                    db: Session = Depends(get_main_session)):
    """Tie an account to one shop, or open it to all. Applies from their next click."""
    form = await request.form()
    target = db.get(User, uid)
    if not target or not target.active:
        raise HTTPException(404, "user not found")
    shop_id = _shop_scope(db, form.get("shop_id"))
    if target.role in ALL_SHOPS and shop_id:
        raise HTTPException(409, ALL_SHOPS[target.role])
    target.shop_id = shop_id
    db.commit()
    return redirect("/users")


@router.post("/users/{uid}/delete")
async def user_delete(uid: int, user=Depends(_require_admin),
                      db: Session = Depends(get_main_session)):
    target = db.get(User, uid)
    if not target:
        raise HTTPException(404, "user not found")
    if target.id == user.id:
        raise HTTPException(400, "You cannot delete your own account")
    admins = db.execute(select(User.id).where(User.role == "admin",
                                              User.active == True)).scalars().all()  # noqa: E712
    if target.role == "admin" and len(admins) <= 1:
        raise HTTPException(400, "Cannot delete the last administrator")
    # deactivate rather than destroy when the account has been used,
    # so history/auth references stay consistent
    target.active = False
    target.username = f"~deleted~{target.username}~{target.id}"
    auth.store.drop_user(target.id)
    db.commit()
    return redirect("/users")


@router.post("/users/{uid}/reset-password")
async def user_reset_password(uid: int, request: Request,
                              user=Depends(_require_admin),
                              db: Session = Depends(get_main_session)):
    form = await request.form()
    target = db.get(User, uid)
    if not target:
        raise HTTPException(404, "user not found")
    pw = str(form.get("password", ""))
    try:
        validate_password(pw)
    except PasswordPolicyError as e:
        raise HTTPException(400, str(e))
    target.password_hash = hash_password(pw)
    target.active = True
    target.must_change_password = False  # the password the admin set stays
    auth.store.drop_user(target.id)  # force re-login everywhere
    db.commit()
    return redirect("/users")


@router.get("/password")
def password_page(request: Request, user=Depends(auth.require_user)):
    return render(request, "password.html", {
        "user": user, "error": "", "ok": "", "page_title": "Change Password"})


@router.post("/password")
async def password_change(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    form = await request.form()
    current = str(form.get("current", ""))
    new = str(form.get("password", ""))
    confirm = str(form.get("confirm", ""))
    error = ok = ""
    if new != confirm:
        error = "New password and confirmation do not match"
    elif not legacy_verify_and_upgrade(db, user, current) \
            and not auth.verify_password(current, user.password_hash):
        error = "Current password is incorrect"
    else:
        try:
            validate_password(new)
        except PasswordPolicyError as e:
            error = str(e)
    if not error:
        was_forced = bool(getattr(user, "must_change_password", False))
        user.password_hash = hash_password(new)
        user.must_change_password = False  # obligation fulfilled
        db.commit()
        if was_forced:
            return redirect("/dashboard")
        ok = "Password changed successfully"
    return render(request, "password.html", {
        "user": user, "error": error, "ok": ok, "page_title": "Change Password"})
