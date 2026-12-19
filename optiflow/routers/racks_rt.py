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
from ..services import racks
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
    rack = racks.find(db, shop.id, rack)
    sheet = racks.lines(db, shop, rack) if rack else []
    return render(request, "stock_verify.html", {
        "user": user, **ctx, "shop": shop, "rack": rack, "sheet": sheet, "racks": racks.summary(db, shop.id),
        "no_rack": racks.NO_RACK, "open": racks.open_count(db, shop.id, rack) if rack else None,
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
        counted = {int(x["id"]): {"qty": x.get("qty"), "shown": x.get("shown")}
                   for x in json.loads(form.get("lines") or "[]")}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(400, "The counted quantities could not be read. Reload the page and try again.")
    try:
        sc, recheck = racks.save(db, shop, rack, counted, finish=form.get("finish") == "1", user_id=user.id)
    except ValueError as e:
        db.rollback()
        return redirect(_url(shop.id, rack, error=str(e)))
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
