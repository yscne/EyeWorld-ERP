"""Inventory: stock levels, movements, serials, adjustments."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Product, Serial, Shop, StockMove, Damage
from ..services import damages as dmg_svc
from ..services.common import on_shelf, stock_by_shop
from ..services.sync_capture import capture, txn
from ..web import (render, redirect, bind, stock_shops, current_shop_id,
                   posted_shop_id, require_shop)

router = APIRouter()


@router.get("/inventory")
def levels(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session),
           shop: str = "", q: str = "", every: int = 0):
    """Stock in one shop (the one picked in the top bar, head office too), or
    in every shop side by side. Goods sent to another shop are no longer here:
    they show there as on the way until they are received. Free to sell = in the shop less what is held
    for customers' orders: the number the POS and the sales order show."""
    if not auth.has_perm(user, "inventory") and user.role not in ("admin", "manager", "cashier"):
        raise HTTPException(403)
    from sqlalchemy import func, or_
    from ..models import Brand, Transfer, TransferLine
    from ..services import node
    from ..services.reservations import held
    from ..services.stock_requests import in_transit_out
    from ..services.tax_categories import Lookup
    shops = stock_shops(db, user)
    may_all = not user.shop_id and not node.is_shop() and len(shops) > 1
    if shop == "all" and may_all:
        shop_id = 0
    elif shop.isdigit() and int(shop) in {s.id for s in shops}:
        shop_id = int(shop)
    else:
        shop_id = current_shop_id(request, shops)
    stmt = select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
    for word in q.split()[:6]:
        like = f"%{word}%"
        stmt = stmt.where(or_(Product.name.ilike(like), Product.item_no.ilike(like), Product.sku.ilike(like),
                              Product.barcode.ilike(like), Product.model.ilike(like), Product.colour.ilike(like),
                              Product.brand_id.in_(select(Brand.id).where(Brand.name.ilike(like)))))
    products = db.execute(stmt.order_by(Product.name)).scalars().all()
    look = Lookup(db)
    rows = []
    if shop_id:
        here = on_shelf(db, shop_id)
        holds = held(db, shop_id)
        coming = dict(db.execute(select(TransferLine.product_id, func.sum(TransferLine.qty))
                                 .join(Transfer, Transfer.id == TransferLine.transfer_id)
                                 .where(Transfer.to_shop == shop_id, Transfer.status == "in_transit")
                                 .group_by(TransferLine.product_id)).all())
        for p in products:
            qty, h, way = here.get(p.id, 0.0), holds.get(p.id, 0.0), float(coming.get(p.id) or 0.0)
            if not every and abs(qty) < 1e-9 and not way:
                continue
            free = round(qty - h, 2)
            rows.append({"product": p, "cat": look.category(p), "qty": round(qty, 2), "held": round(h, 2),
                         "free": free, "coming": round(way, 2), "value": round(qty * (p.cost or 0), 2),
                         "state": "out" if free <= 0 else ("low" if free <= (p.min_level or 0) else "ok")})
    else:
        by_shop = stock_by_shop(db, [s.id for s in shops])
        sent: dict[int, float] = {}
        for (sid, pid), n in in_transit_out(db).items():
            if sid in by_shop:
                sent[pid] = sent.get(pid, 0.0) + n
        for p in products:
            per = {s.id: by_shop[s.id].get(p.id, 0.0) for s in shops}
            total = round(sum(per.values()) + sent.get(p.id, 0.0), 2)
            if not every and abs(total) < 1e-9:
                continue
            rows.append({"product": p, "cat": look.category(p), "per": per, "coming": round(sent.get(p.id, 0.0), 2), "qty": total,
                         "value": round(total * (p.cost or 0), 2),
                         "state": "out" if total <= 0 else ("low" if total <= (p.min_level or 0) else "ok")})
    return render(request, "inventory.html", {
        "user": user, "rows": rows, "shops": shops, "shop_id": shop_id, "may_all": may_all,
        "shop": next((s for s in shops if s.id == shop_id), None), "q": q, "every": every,
        "total_qty": round(sum(r["qty"] for r in rows), 2),
        "total_value": round(sum(r["value"] for r in rows), 2),
        "page_title": "Stock Levels",
    })


@router.get("/inventory/movements")
def movements(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(StockMove).order_by(StockMove.id.desc()).limit(200)).scalars().all()
    pname = {p.id: p for p in db.execute(select(Product)).scalars()}
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    return render(request, "movements.html", {"user": user, "rows": rows, "pname": pname, "shops": shops,
                                              "page_title": "Stock Movements"})


@router.get("/inventory/serials")
def serials(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Serial).order_by(Serial.id.desc()).limit(300)).scalars().all()
    pname = {p.id: p for p in db.execute(select(Product)).scalars()}
    return render(request, "serials.html", {"user": user, "rows": rows, "pname": pname,
                                            "page_title": "Serial Items"})


@router.get("/inventory/adjust")
async def adjust_form(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    products = db.execute(select(Product).where(Product.active == True).order_by(Product.name)).scalars().all()  # noqa: E712
    shops = stock_shops(db, user)
    return render(request, "adjust.html", {"user": user, "products": products,
                                           "shops": shops, "shop_id": current_shop_id(request, shops),
                                           "shop_form": "adjForm",
                                           "stock": stock_by_shop(db, [s.id for s in shops]),
                                           "error": request.query_params.get("error", ""),
                                           "page_title": "Stock Adjustment"})


@router.post("/inventory/adjust")
async def adjust_post(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services.common import validate_narration
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
    pid = int(form.get("product_id", 0))
    qty = float(form.get("qty", 0) or 0)
    reason = form.get("reason", "adjust")
    note = str(form.get("note", "") or "").strip()
    err = validate_narration(note, "Narration / note")
    p = db.get(Product, pid)
    if not p or not p.active:
        err = "Please choose a valid product."
    elif abs(qty) < 1e-9:
        err = "Quantity cannot be zero — use a positive number to add stock, negative to remove."
    if err:
        from urllib.parse import quote
        return redirect(f"/inventory/adjust?error={quote(err)}")
    move = StockMove(
        product_id=pid, shop_id=shop_id, qty=qty, unit_cost=p.cost,
        reason=reason, ref_type="adjust", ref_id=0,
        note=note,
    )
    with txn() as t:
        db.add(move)
        capture(db, move, "insert", t)
    db.commit()
    return redirect("/inventory")


# ------------------------------------------------------------- barcodes
@router.get("/inventory/barcodes")
def barcodes_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "inventory"):
        raise HTTPException(403)
    rows = db.execute(select(Product).order_by(Product.item_no, Product.sku)).scalars().all()
    missing = sum(1 for p in rows if not p.item_no)
    shops = db.execute(select(Shop).where(Shop.barcode_no != "").order_by(Shop.barcode_no)).scalars().all()
    from ..models import PurchaseOrder
    lot_po = dict(db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(
        PurchaseOrder.id.in_(select(Product.lot_po_id).where(Product.lot_po_id.is_not(None))))).all())
    return render(request, "barcodes.html", {
        "user": user, "rows": rows, "missing": missing, "shops": shops, "lot_po": lot_po,
        "page_title": "Barcode Management"})


@router.post("/inventory/barcodes/generate")
def barcodes_generate(user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "inventory"):
        raise HTTPException(403)
    from ..services import barcodes as bsvc
    try:
        bsvc.number_missing(db)
        db.commit()
    except ValueError as e:
        raise HTTPException(409, str(e))
    return redirect("/inventory/barcodes")


@router.post("/inventory/barcodes/{product_id}")
async def barcode_set(product_id: int, request: Request,
                      user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """The maker's barcode on the box: a second code that finds the product."""
    if not auth.has_perm(user, "inventory"):
        raise HTTPException(403)
    from ..services import barcodes as bsvc
    form = await request.form()
    code = (form.get("barcode") or "").strip()[:40]
    p = db.get(Product, product_id)
    if not p:
        raise HTTPException(404)
    err = bsvc.maker_code_problem(db, code, p.id)
    if err:
        raise HTTPException(409, err)
    with txn() as t:
        p.barcode = code
        capture(db, p, "update", t)
    db.commit()
    return redirect("/inventory/barcodes")


# ------------------------------------------------------- damage register
def _can_manage_damages(user) -> bool:
    return auth.has_perm(user, "inventory") or auth.has_perm(user, "accounting")


@router.get("/inventory/damages")
def damages_page(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    if not _can_manage_damages(user):
        raise HTTPException(403)
    rows = dmg_svc.register(db)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    totals = dmg_svc.reason_totals(db)
    shops = stock_shops(db, user)
    return render(request, "damages.html", {
        "user": user, "rows": rows, "products": products,
        "reasons": dmg_svc.REASONS, "totals": totals,
        "loss_total": sum(totals.values()),
        "shops": shops, "shop_id": current_shop_id(request, shops), "shop_form": "dmgForm",
        "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "page_title": "Damage Register"})


@router.post("/inventory/damages")
async def damages_record(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "inventory"):
        raise HTTPException(403)
    from ..services.common import validate_narration
    form = await request.form()
    note = str(form.get("note", "") or "").strip()
    err = validate_narration(note, "Damage note")
    if err:
        raise HTTPException(400, err)
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
    try:
        dmg_svc.record(
            db, product_id=int(form.get("product_id", 0) or 0),
            qty=float(form.get("qty", 0) or 0),
            reason=form.get("reason", "damaged"),
            note=note,
            shop_id=shop_id,
            serial_id=int(form["serial_id"]) if form.get("serial_id") else None,
            user_id=user.id)
        db.commit()
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    return redirect("/inventory/damages")


def _require_damage_shop(db: Session, user, damage_id: int) -> None:
    dmg = db.get(Damage, damage_id)
    if not dmg:
        raise HTTPException(404)
    require_shop(user, dmg.shop_id)


@router.post("/inventory/damages/{damage_id}/writeoff")
def damages_writeoff(damage_id: int, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    if not _can_manage_damages(user):
        raise HTTPException(403)
    _require_damage_shop(db, user, damage_id)
    try:
        dmg_svc.write_off(db, damage_id, user_id=user.id)
        db.commit()
    except ValueError as e:
        raise HTTPException(409, str(e))
    return redirect("/inventory/damages")


@router.post("/inventory/damages/{damage_id}/recover")
def damages_recover(damage_id: int, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    if not _can_manage_damages(user):
        raise HTTPException(403)
    _require_damage_shop(db, user, damage_id)
    try:
        dmg_svc.recover(db, damage_id, user_id=user.id)
        db.commit()
    except ValueError as e:
        raise HTTPException(409, str(e))
    return redirect("/inventory/damages")
