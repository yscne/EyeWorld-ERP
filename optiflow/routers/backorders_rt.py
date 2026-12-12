"""POS backorders: review unfulfilled demand and raise purchase orders."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Backorder, Customer, Product, Shop
from ..services import backorders as bo_svc
from ..web import redirect, render, require_shop

router = APIRouter()


@router.get("/backorders")
def backorders_page(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager", "head_office"):
        raise HTTPException(403, "Only an admin, the head office or a manager can view backorders")
    rows = bo_svc.open_rows(db)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    customers = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "backorders.html", {
        "user": user, "rows": rows, "products": products,
        "customers": customers,
        "shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "page_title": "POS Backorders"})


@router.post("/backorders/create-pos")
async def create_pos(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager", "head_office"):
        raise HTTPException(403, "Only an admin, the head office or a manager can create POs")
    # goods must arrive where they were sold, so every shop gets its own POs
    created = []
    for shop_id in sorted({b.shop_id for b in bo_svc.open_rows(db, user.shop_id) if b.status == "open"}):
        created += bo_svc.create_purchase_orders(db, shop_id=shop_id, user_id=user.id)
    db.commit()
    pos = [c for c in created if c.get("po_id")]
    skipped = sum(len(c.get("skipped_no_supplier", [])) for c in created)
    msg = f"Created {len(pos)} purchase order(s)"
    if skipped:
        msg += f"; {skipped} backorder(s) skipped (no supplier resolvable)"
    return redirect(f"/backorders?msg={msg.replace(' ', '+')}")


@router.post("/backorders/{bo_id}/cancel")
def cancel(bo_id: int, user=Depends(auth.require_user),
           db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager", "head_office"):
        raise HTTPException(403, "Only an admin, the head office or a manager can cancel backorders")
    bo = db.get(Backorder, bo_id)
    if not bo or bo.status in ("received", "cancelled"):
        raise HTTPException(404, "backorder not open")
    require_shop(user, bo.shop_id)
    bo.status = "cancelled"
    from ..services.sync_capture import capture
    capture(db, bo, "update")
    db.commit()
    return redirect("/backorders")
