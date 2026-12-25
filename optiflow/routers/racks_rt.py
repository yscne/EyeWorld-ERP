"""Rack numbers and Verify Stock: count a rack against the books."""
from __future__ import annotations

import json
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Product, Shop, StockCount, User
from ..services import racks, purchase_entry
from ..services.barcodes import resolve
from ..services.reservations import held
from ..web import posted_shop_id, redirect, render, shop_context

router = APIRouter()
_stock = auth.require_perm("inventory")


def _shop(request: Request, db: Session, user) -> tuple[Shop, dict]:
    """The shop in the address when the account may use it, else the one last picked."""
    ctx = shop_context(request, db, user, stock=True)
    raw = request.query_params.get("shop", "")
    if raw in {str(s.id) for s in ctx["shops"]}:
        ctx["shop_id"] = int(raw)
    return db.get(Shop, ctx["shop_id"]), ctx


def _url(shop_id: int, rack: str, **more) -> str:
    return f"/inventory/verify?shop={shop_id}&rack={quote(rack)}" + "".join(f"&{k}={quote(str(v))}" for k, v in more.items())


@router.get("/inventory/verify")
def verify_page(request: Request, rack: str = "", user=Depends(_stock), db: Session = Depends(get_main_session)):
    shop, ctx = _shop(request, db, user)
    orders = purchase_entry.available(db, shop.id)
    code = request.query_params.get("po", "").strip().upper()
    po = next((p for p in orders if p.number == code), None)
    if code and not po:
        return redirect(_url(shop.id, "", error="Purchase order not found in this shop."))
    rack = racks.clean(rack) if po else racks.find(db, shop.id, rack)
    saved_racks = {}
    if po:
        sheet, saved_racks = racks.incoming(db, shop, po, rack)
    else:
        sheet = racks.lines(db, shop, rack) if rack else []
    open_sc = racks.open_count(db, shop.id, rack) if rack and not po else None
    day = racks.incoming_day(db, po, rack) if po and rack else open_sc.count_date if open_sc else None
    today = racks.count_day(None)
    return render(request, "stock_verify.html", {
        "user": user, **ctx, "shop": shop, "rack": rack, "sheet": sheet, "racks": racks.summary(db, shop.id),
        "orders": orders, "po": po, "saved_racks": saved_racks,
        "no_rack": racks.NO_RACK, "open": open_sc,
        "count_date": min(day or today, today.replace(hour=23)).strftime("%Y-%m-%d"), "max_date": today.strftime("%Y-%m-%d"),
        "saved": request.query_params.get("saved") == "1", "recheck": sum(1 for x in sheet if x["recheck"]),
        "error": request.query_params.get("error", "")[:200], "page_title": "Verify Stock"})


@router.get("/inventory/verify/find")
def verify_find(request: Request, code: str = "", user=Depends(_stock), db: Session = Depends(get_main_session)):
    """The product a scanned or typed code names, as a line of the sheet."""
    shop, _ = _shop(request, db, user)
    hit = resolve(db, code)
    p = hit.product if hit else None
    if p is None or p.kind == "service":
        return {"line": None}
    shelf, away = racks.shelf_stock(db, shop.id)
    return {"line": racks.line(p, shop, shelf.get(p.id, 0.0), away.get(p.id, 0.0), held(db, shop.id).get(p.id, 0.0),
                               racks.racks_of(db, shop.id).get(p.id, ""))}


@router.post("/inventory/verify")
async def verify_save(request: Request, user=Depends(_stock), db: Session = Depends(get_main_session)):
    form = await request.form()
    shop = db.get(Shop, posted_shop_id(request, db, user, form.get("shop_id"), stock=True))
    rack = racks.clean(form.get("rack"))
    if not rack:
        raise HTTPException(400, "Type the rack number first.")
    try:
        data = json.loads(form.get("lines") or "[]")
        counted = {int(x["id"]): {"qty": x.get("qty"), "shown": x.get("shown")}
                   for x in data}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(400, "The counted quantities could not be read. Reload the page and try again.")
    code = (form.get("po") or "").strip().upper()
    try:
        day = racks.count_day(form.get("count_date"))
        if code:
            po = next((p for p in purchase_entry.available(db, shop.id) if p.number == code), None)
            if not po or rack == racks.NO_RACK:
                raise HTTPException(400, "Choose a valid order and rack.")
            racks.save_incoming(db, po, rack, counted, user.id, day)
            db.commit()
            return redirect(_url(shop.id, rack, po=code, saved=1))
        moves = [int(x["id"]) for x in data if x.get("move") and x.get("qty") is not None]
        if moves and rack != racks.NO_RACK:
            current = racks.racks_of(db, shop.id)
            if any(current.get(int(x["id"]), "") != x.get("from_rack", "") for x in data if x.get("move")):
                raise ValueError("A product changed racks. Check the rack again.")
            racks.set_rack(db, shop.id, moves, rack, user_id=user.id)
        sc, recheck = racks.save(db, shop, rack, counted, finish=form.get("finish") == "1", user_id=user.id, day=day)
    except ValueError as e:
        db.rollback()
        return redirect(_url(shop.id, rack, po=code, error=str(e)))
    db.commit()
    if sc.status == "posted":
        return redirect(f"/counts/{sc.id}?posted=1")
    return redirect(_url(shop.id, rack, saved=1))


def verified_page(request: Request, db: Session, user, sc: StockCount):
    """A finished rack (opened from Stock Counts)."""
    if sc.status == "open":
        return redirect(_url(sc.shop_id, sc.rack))
    sheet = json.loads(sc.lines_json or "[]")
    by = db.get(User, sc.posted_by) if sc.posted_by else None
    return render(request, "stock_verified.html", {
        "user": user, "sc": sc, "shop": db.get(Shop, sc.shop_id), "sheet": sheet, "t": racks.totals(sheet),
        "by": (by.full_name or by.username) if by else "", "no_rack": racks.NO_RACK,
        "done": request.query_params.get("posted") == "1", "page_title": f"Rack check {sc.number}"})


@router.get("/inventory/racks")
def racks_page(request: Request, user=Depends(_stock), db: Session = Depends(get_main_session)):
    shop, ctx = _shop(request, db, user)
    shelf, _ = racks.shelf_stock(db, shop.id)
    where = racks.racks_of(db, shop.id)
    rows = [{k: v for k, v in racks.line(p, shop, shelf.get(p.id, 0.0), rack=where.get(p.id, "")).items()
             if k in ("product_id", "barcode", "sku", "name", "brand", "category", "model", "colour", "size", "system_qty", "rack")}
            for p in db.execute(select(Product).where(Product.kind != "service").order_by(Product.name)).scalars().unique()
            if p.active or shelf.get(p.id)]
    return render(request, "racks.html", {
        "user": user, **ctx, "shop": shop, "rows": rows, "racks": racks.summary(db, shop.id), "no_rack": racks.NO_RACK,
        "page_title": "Rack Numbers"})


@router.post("/inventory/racks/set")
async def racks_set(request: Request, user=Depends(_stock), db: Session = Depends(get_main_session)):
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
    try:
        ids = [int(x) for x in json.loads(form.get("ids") or "[]")]
    except (ValueError, TypeError):
        raise HTTPException(400, "Pick the products again.")
    rack = racks.clean(form.get("rack"))
    if str(form.get("rack") or "").strip() and not rack:
        raise HTTPException(400, "A rack number is letters and digits, for example A1 or 12.")
    n = racks.set_rack(db, shop_id, ids, rack, user_id=user.id)
    db.commit()
    return {"changed": n, "rack": "" if rack == racks.NO_RACK else rack}
