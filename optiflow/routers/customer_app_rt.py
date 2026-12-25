"""The customer app: its pages and API under /app, and the staff's side of it.

Everything customers reach is under /app and nothing else is, so that one path
can be opened to the internet while the ERP itself stays private.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_main_session
from ..models import (AppAccount, AppRxPhoto, Appointment, Customer, Product, ProductPhoto, SalesOrder, Shop)
from ..security import RateLimiter, client_ip
from ..services import customer_app as app_svc
from ..services import node
from ..services.customer_app import AppError, saving
from ..services.sync_capture import reset_actor, set_actor
from ..web import redirect, render, require_shop

router = APIRouter()
COOKIE = "of_app"
FILES = config.BUNDLE_DIR / "optiflow" / "static" / "customer"
MAX_BODY = 8_000_000            # a few photos of prescriptions

_TEST = os.environ.get("OPTIFLOW_TEST_MODE") == "1"
_tries = RateLimiter(window_seconds=60, max_events=100000 if _TEST else 20)          # per address
_wrong = RateLimiter(lockout_seconds=300, lockout_after=5)                              # per phone number
_sign_ups = RateLimiter(window_seconds=3600, max_events=100000 if _TEST else 40)     # a shop's Wi-Fi is one address


# ------------------------------------------------------------------ guards
def _open(db: Session = Depends(get_main_session)) -> Session:
    """The app runs on the main computer, while it is switched on."""
    if node.is_shop() or not app_svc.settings(db)["enabled"]:
        raise HTTPException(503, "The app is closed for now. Please call or visit the shop.")
    return db


def _me(request: Request, db: Session = Depends(_open)) -> AppAccount:
    acct = app_svc.account_for(db, request.cookies.get(COOKIE))
    if acct is None:
        raise HTTPException(401, "Log in to go on.")
    return acct


def _do(db: Session, acct: AppAccount | None, work):
    """Run one customer action and save it, naming the customer in the audit trail."""
    tok = set_actor(None, f"app {acct.phone if acct else ''}".strip())
    try:
        with saving(db):
            return work()
    except AppError as e:
        raise HTTPException(409, {"detail": str(e), "field": e.field})
    except ValueError as e:                 # a rule of the ERP itself
        raise HTTPException(409, {"detail": f"{str(e)[:1].upper()}{str(e)[1:]}", "field": ""})
    finally:
        reset_actor(tok)


def _signed_in(request: Request, db: Session, acct: AppAccount, token: str) -> JSONResponse:
    resp = JSONResponse(app_svc.me(db, acct))
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"
    resp.set_cookie(COOKIE, token, max_age=app_svc.SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=https,
                    path=f"{request.scope.get('of_base', '')}/app")
    return resp


def _gate(request: Request, phone) -> str:
    if not _tries.allow(client_ip(request)):
        raise HTTPException(429, "Too many tries. Wait a minute and try again.")
    key = "".join(ch for ch in str(phone or "") if ch.isdigit())[-10:]
    left = _wrong.locked(key)
    if left:
        raise HTTPException(429, f"Too many wrong tries. Try again in {max(left // 60, 1)} minutes.")
    return key


# ------------------------------------------------------------------- pages
def _version() -> str:
    return format(max((int(f.stat().st_mtime) for f in FILES.iterdir()), default=0), "x")


@router.get("/app/", response_class=HTMLResponse)
def app_page(db: Session = Depends(get_main_session)):
    import html
    page = (FILES / "index.html").read_text(encoding="utf-8")
    page = page.replace("{{name}}", html.escape(app_svc.settings(db)["name"])).replace("{{v}}", _version())
    return HTMLResponse(page, headers={"cache-control": "no-cache"})


@router.get("/app")
def app_page_bare():
    return redirect("/app/")        # the app's own links are relative to /app/


@router.get("/app/manifest.json")
def app_manifest(db: Session = Depends(get_main_session)):
    text = (FILES / "manifest.json").read_text(encoding="utf-8")
    return Response(text.replace("{{name}}", json.dumps(app_svc.settings(db)["name"])[1:-1]), media_type="application/manifest+json")


@router.get("/app/sw.js")
def app_worker():
    js = (FILES / "sw.js").read_text(encoding="utf-8").replace("{{v}}", _version())
    return Response(js, media_type="text/javascript", headers={"cache-control": "no-cache"})


@router.get("/app/static/{name}")
def app_file(name: str):
    if not re.fullmatch(r"[a-z0-9-]+\.(js|css|png|svg)", name) or not (FILES / name).is_file():
        raise HTTPException(404)
    return FileResponse(str(FILES / name), headers={"cache-control": "public, max-age=604800"})


@router.get("/app/photo/{name}")
def app_photo(name: str):
    if not re.fullmatch(r"\d+-[0-9a-f]{12}\.(jpg|png|webp)", name):
        raise HTTPException(404)
    path = app_svc.photo_folder() / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(str(path), headers={"cache-control": "public, max-age=31536000, immutable"})


# --------------------------------------------------------------------- API
@router.get("/app/api/start")
def api_start(request: Request, db: Session = Depends(_open)):
    """What the app needs to open: the shops, and who is signed in."""
    acct = app_svc.account_for(db, request.cookies.get(COOKIE))
    return {"name": app_svc.settings(db)["name"], "me": app_svc.me(db, acct) if acct else None,
            "shops": [{"id": s.id, "name": s.name, "address": s.address, "phone": s.phone} for s in app_svc.shops(db)],
            "purposes": app_svc.PURPOSES, "book_days": app_svc.BOOK_DAYS}


@router.post("/app/api/signup")
def api_signup(request: Request, data: dict = Body(...), db: Session = Depends(_open)):
    _gate(request, data.get("phone"))
    if not _sign_ups.allow(client_ip(request)):
        raise HTTPException(429, "Too many new accounts from this connection. Try again later.")

    def work():
        acct = app_svc.sign_up(db, data)
        return acct, app_svc.open_session(db, acct)
    return _signed_in(request, db, *_do(db, None, work))


@router.post("/app/api/login")
def api_login(request: Request, data: dict = Body(...), db: Session = Depends(_open)):
    key = _gate(request, data.get("phone"))

    def work():
        acct = app_svc.log_in(db, data.get("phone"), data.get("password"))
        return acct, app_svc.open_session(db, acct)
    try:
        done = _do(db, None, work)
    except HTTPException:
        _wrong.fail(key)
        raise
    _wrong.reset(key)
    return _signed_in(request, db, *done)


@router.post("/app/api/reset")
def api_reset(request: Request, data: dict = Body(...), db: Session = Depends(_open)):
    """A new password, with the code from the shop."""
    key = _gate(request, data.get("phone"))

    def work():
        acct = app_svc.reset_password(db, data.get("phone"), data.get("code"), data.get("password"))
        return acct, app_svc.open_session(db, acct)
    try:
        done = _do(db, None, work)
    except HTTPException as e:
        if isinstance(e.detail, dict) and e.detail.get("field") == "code":
            _wrong.fail(key)
        raise
    _wrong.reset(key)
    return _signed_in(request, db, *done)


@router.post("/app/api/logout")
def api_logout(request: Request, db: Session = Depends(_open)):
    with saving(db):
        app_svc.sign_out(db, request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path=f"{request.scope.get('of_base', '')}/app")
    return resp


@router.post("/app/api/me")
def api_me_save(data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    _do(db, acct, lambda: app_svc.update_details(db, acct, data))
    return app_svc.me(db, acct)


@router.post("/app/api/code")
def api_code(request: Request, data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    """The code from the shop: their prescriptions and purchases show from now on."""
    key = _gate(request, acct.phone)
    try:
        _do(db, acct, lambda: app_svc.use_code(db, acct, data.get("code")))
    except HTTPException:
        _wrong.fail(key)
        raise
    _wrong.reset(key)
    return app_svc.me(db, acct)


@router.post("/app/api/close")
def api_close(request: Request, data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    key = _gate(request, acct.phone)
    try:
        _do(db, acct, lambda: app_svc.close(db, acct, data.get("password")))
    except HTTPException:
        _wrong.fail(key)
        raise
    return {"ok": True}


def _shop(db: Session, raw) -> Shop:
    try:
        return app_svc.shop_of(db, raw)
    except AppError as e:
        raise HTTPException(409, {"detail": str(e), "field": e.field})


@router.get("/app/api/products")
def api_products(shop: int, q: str = "", category: str = "", brand: str = "", sort: str = "", page: int = 1,
                 acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.catalogue(db, _shop(db, shop), q=q[:80], category=category, brand=brand, sort=sort, page=page)


@router.get("/app/api/products/{pid}")
def api_product(pid: int, shop: int, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    found = app_svc.product(db, _shop(db, shop), pid)
    if not found:
        raise HTTPException(404, "This item is no longer sold in the app.")
    return found


@router.get("/app/api/lenses")
def api_lenses(shop: int, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.lenses(db, _shop(db, shop))


@router.post("/app/api/quote")
def api_quote(data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    try:
        return app_svc.quote(db, _shop(db, data.get("shop_id")), data.get("items"))
    except AppError as e:
        raise HTTPException(409, {"detail": str(e), "field": e.field})


@router.get("/app/api/prescriptions")
def api_prescriptions(acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.prescriptions(db, acct)


@router.get("/app/api/orders")
def api_orders(acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.my_orders(db, acct)


def _order(db: Session, acct: AppAccount, oid: int) -> SalesOrder:
    order = app_svc.find_order(db, acct, oid)
    if order is None:
        raise HTTPException(404, "That order was not found.")
    return order


@router.post("/app/api/orders")
def api_order(data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    order = _do(db, acct, lambda: app_svc.place_order(db, acct, data))
    return app_svc.order_detail(db, order)


@router.get("/app/api/orders/{oid}")
def api_order_view(oid: int, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.order_detail(db, _order(db, acct, oid))


@router.post("/app/api/orders/{oid}/cancel")
def api_order_cancel(oid: int, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    _do(db, acct, lambda: app_svc.cancel_order(db, acct, _order(db, acct, oid)))
    return app_svc.order_detail(db, _order(db, acct, oid))


@router.get("/app/api/slots")
def api_slots(shop: int, date: str, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    try:
        return app_svc.free_slots(db, _shop(db, shop), date)
    except AppError as e:
        raise HTTPException(409, {"detail": str(e), "field": e.field})


@router.get("/app/api/bookings")
def api_bookings(acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    return app_svc.bookings(db, acct)


@router.post("/app/api/bookings")
def api_book(data: dict = Body(...), acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    _do(db, acct, lambda: app_svc.book(db, acct, data))
    return app_svc.bookings(db, acct)


@router.post("/app/api/bookings/{bid}/cancel")
def api_book_cancel(bid: int, acct: AppAccount = Depends(_me), db: Session = Depends(_open)):
    _do(db, acct, lambda: app_svc.cancel_booking(db, acct, bid))
    return app_svc.bookings(db, acct)


# ------------------------------------------------------------- staff screens
@router.get("/customer-app")
def staff_page(request: Request, user=Depends(auth.require_perm("crm")), db: Session = Depends(get_main_session)):
    people = db.execute(select(AppAccount).where(AppAccount.closed_at.is_(None))
                        .order_by(AppAccount.id.desc()).limit(50)).scalars().all()
    orders = db.execute(select(SalesOrder).where(SalesOrder.app_account_id.is_not(None))
                        .order_by(SalesOrder.created_at.desc()).limit(50)).scalars().all()
    booked = db.execute(select(Appointment).where(Appointment.app_account_id.is_not(None))
                        .order_by(Appointment.created_at.desc()).limit(50)).scalars().all()
    ids = {x.customer_id for x in [*people, *orders, *booked]}
    s = app_svc.settings(db)
    waiting = db.execute(select(func.count(SalesOrder.id)).where(
        SalesOrder.app_account_id.is_not(None), SalesOrder.status == "open",
        SalesOrder.app_confirmed_at.is_(None))).scalar() or 0
    total = db.execute(select(func.count(AppAccount.id)).where(AppAccount.closed_at.is_(None))).scalar() or 0
    from .sync_rt import _addresses
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    here = [f"{a['url']}/app" for a in _addresses(port) if "Tailscale" not in a["how"] and "//127." not in a["url"]]
    return render(request, "customer_app.html", {
        "user": user, "people": people, "orders": orders, "booked": booked, "waiting": waiting, "total": total,
        "custs": {c.id: c for c in db.execute(select(Customer).where(Customer.id.in_(ids))).scalars()},
        "shops": {x.id: x for x in db.execute(select(Shop).order_by(Shop.name)).scalars()},
        "state": app_svc.order_state, "purposes": app_svc.PURPOSES, "s": s, "here": here,
        "on_main": not node.is_shop(), "page_title": "Customer App"})


@router.post("/customer-app/settings")
async def staff_settings(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role != "admin" or user.shop_id:
        raise HTTPException(403, "Only an administrator can change the customer app.")
    if node.is_shop():
        raise HTTPException(409, "Open the main computer to change the customer app.")
    form = await request.form()
    url = str(form.get("url") or "").strip().rstrip("/")
    if url and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[\w./-]*)?", url):
        raise HTTPException(400, "The app's address has to start with https://")
    shown = {str(x) for x in form.getlist("shop")}
    all_shops = db.execute(select(Shop).where(Shop.active == True, Shop.is_head_office == False)).scalars()  # noqa: E712
    app_svc.save_settings(db, enabled=form.get("enabled") == "on", url=url,
                          name=" ".join(str(form.get("name") or "").split())[:40] or "Silvan Eye Optics",
                          hidden_shops=[x.id for x in all_shops if str(x.id) not in shown])
    db.commit()
    return redirect("/customer-app?saved=1#settings")


@router.post("/customer-app/key")
def staff_key(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """A new key for the web app's host: the one before stops working."""
    if user.role != "admin" or user.shop_id:
        raise HTTPException(403, "Only an administrator can change the customer app.")
    if node.is_shop():
        raise HTTPException(409, "Open the main computer to change the customer app.")
    app_svc.save_settings(db, host_key=secrets.token_urlsafe(32))
    db.commit()
    return redirect("/customer-app#hostkey")


@router.post("/customers/{cid}/app-code")
def staff_code(cid: int, user=Depends(auth.require_perm("crm")), db: Session = Depends(get_main_session)):
    acct = app_svc.account_of(db, cid)
    if acct is None:
        raise HTTPException(409, "This customer has no app account yet. They sign up in the app first.")
    app_svc.make_code(db, acct)
    db.commit()
    return redirect(f"/customers/{cid}#app")


@router.post("/orders/{order_id}/app-confirm")
def staff_confirm(order_id: int, user=Depends(auth.require_perm("pos")), db: Session = Depends(get_main_session)):
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    require_shop(user, order.shop_id)
    missing = app_svc.missing_power(db, order)
    if missing:
        raise HTTPException(409, f"Fill in the power first (press Edit): {', '.join(dict.fromkeys(missing))}.")
    try:
        app_svc.confirm_order(db, order, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.get("/orders/{order_id}/app-photo/{n}")
def staff_rx_photo(order_id: int, n: int, user=Depends(auth.require_perm("pos")),
                   db: Session = Depends(get_main_session)):
    rows = db.execute(select(AppRxPhoto).where(AppRxPhoto.order_id == order_id).order_by(AppRxPhoto.id)).scalars().all()
    if not 0 <= n < len(rows):
        raise HTTPException(404)
    data = base64.b64decode(rows[n].data)
    return Response(data, media_type=app_svc.picture_type(data) or "application/octet-stream",
                    headers={"cache-control": "private, max-age=3600"})


def _main_product(db: Session, pid: int) -> Product:
    if node.is_shop():
        raise HTTPException(409, "Product photos are added on the main computer.")
    p = db.get(Product, pid)
    if not p:
        raise HTTPException(404)
    return p


@router.post("/products/{pid}/photos")
async def staff_photo_add(pid: int, request: Request, user=Depends(auth.require_perm("inventory")),
                          db: Session = Depends(get_main_session)):
    p = _main_product(db, pid)
    form = await request.form()
    files = [f for f in form.getlist("photo") if getattr(f, "filename", "")]
    try:
        if not files:
            raise ValueError("choose a picture first")
        have = db.execute(select(func.count(ProductPhoto.id)).where(ProductPhoto.product_id == pid)).scalar() or 0
        if have + len(files) > 6:
            raise ValueError("a product can have 6 photos")
        for f in files:
            app_svc.add_photo(db, p, await f.read())
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/products/{pid}/edit#photos")


@router.post("/products/{pid}/photos/{photo_id}/delete")
def staff_photo_drop(pid: int, photo_id: int, user=Depends(auth.require_perm("inventory")),
                     db: Session = Depends(get_main_session)):
    _main_product(db, pid)
    row = db.get(ProductPhoto, photo_id)
    if row and row.product_id == pid:
        app_svc.drop_photo(db, row)
        db.commit()
    return redirect(f"/products/{pid}/edit#photos")
