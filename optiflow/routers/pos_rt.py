"""Point of Sale: fast product search, cart, payment, receipt."""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Customer, Freelancer, Payment, Product, Sale, SaleLine, Serial, Shift, Staff, StockMove
from ..services import sales as sales_svc
from ..web import render, redirect, parse_lines_json

router = APIRouter()


@router.get("/pos")
def pos_home(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session), customer_id: int = 0):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403, "no POS permission")
    open_shift = db.execute(
        select(Shift).where(Shift.status == "open").order_by(Shift.id.desc()).limit(1)
    ).scalar_one_or_none()
    products = db.execute(select(Product).where(Product.active == True).order_by(Product.name)).scalars().all()  # noqa: E712
    customers = db.execute(select(Customer).where(Customer.active == True).order_by(Customer.name)).scalars().all()  # noqa: E712
    sellers = db.execute(
        select(Staff).where(Staff.active == True,  # noqa: E712
                            Staff.role.in_(["sales", "manager", "optometrist"]))
        .order_by(Staff.name)).scalars().all()
    promoters = db.execute(
        select(Freelancer).where(Freelancer.active == True)  # noqa: E712
        .order_by(Freelancer.name)).scalars().all()
    from ..services.common import stock_map
    stock_of = stock_map(db)
    return render(request, "pos.html", {
        "user": user, "products": products, "customers": customers,
        "sellers": sellers, "promoters": promoters, "stock_of": stock_of,
        "open_shift": open_shift, "f_customer": customer_id,
        "page_title": "Point of Sale",
    })


@router.post("/pos/checkout")
async def checkout(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403, "no POS permission")
    form = await request.form()
    cart_raw = form.get("cart")
    if not cart_raw or not str(cart_raw).strip():
        raise HTTPException(400, "The cart was empty — please scan or pick the items again.")
    try:
        payload = json.loads(cart_raw)
    except (ValueError, TypeError):
        raise HTTPException(400, "The cart data was unreadable — please reload the POS screen and try again.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "The cart data was unreadable — please reload the POS screen and try again.")
    items, payments = payload.get("items", []), payload.get("payments", [])
    if not items:
        raise HTTPException(400, "empty cart")
    customer_id = payload.get("customer_id") or None
    # Walk-in capture: when no customer is chosen, the cashier may record the
    # buyer's name/phone; the phone links the sale to a real customer record.
    if not customer_id:
        wphone = str(payload.get("walkin_phone", "") or "").strip()
        wname = str(payload.get("walkin_name", "") or "").strip()
        if wphone:
            digits = "".join(ch for ch in wphone if ch.isdigit())
            if not (7 <= len(digits) <= 15):
                raise HTTPException(400, "Walk-in phone number looks invalid — "
                                         "enter 7–15 digits or leave it blank.")
            from sqlalchemy import select as _sel
            existing = db.execute(_sel(Customer).where(
                Customer.phone == digits)).scalars().first()
            if existing:
                customer_id = existing.id
            else:
                cust = Customer(name=wname or f"Walk-in {digits[-4:]}",
                                phone=digits, source="walk_in")
                db.add(cust)
                db.flush()
                customer_id = cust.id
    shop_id = int(payload.get("shop_id", 1))
    disc_amt = float(payload.get("discount", 0) or 0)
    redeem_pts = int(payload.get("redeem_points", 0) or 0)
    redeem_used = 0
    if redeem_pts > 0 and customer_id:
        c_obj = db.get(Customer, customer_id)
        avail = int(getattr(c_obj, "loyalty_points", 0) or 0) if c_obj else 0
        redeem_used = min(redeem_pts, avail)
        disc_amt = round(disc_amt + redeem_used * 0.01, 2)
    sale = sales_svc.create_sale(
        db,
        shop_id=shop_id,
        cashier_id=user.id,
        items=items,
        payments=payments,
        customer_id=customer_id,
        prescription_id=payload.get("prescription_id") or None,
        discount=disc_amt,
        seller_id=payload.get("seller_id") or None,
        freelancer_id=payload.get("freelancer_id") or None,
    )
    if redeem_used > 0 and sale.customer_id:
        from ..services.clinical import redeem_loyalty
        redeem_loyalty(db, sale.customer_id, redeem_used, sale=sale, shop_id=sale.shop_id)
    shift = db.execute(select(Shift).where(Shift.status == "open").order_by(Shift.id.desc()).limit(1)).scalar_one_or_none()
    sales_svc.attach_shift(db, sale, shift.id if shift else None)
    db.commit()
    return redirect(f"/pos/receipt/{sale.id}")


@router.get("/pos/receipt/{sale_id}")
def receipt(sale_id: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404)
    lines = db.execute(select(SaleLine).where(SaleLine.sale_id == sale.id)).scalars().all()
    pays = db.execute(select(Payment).where(Payment.sale_id == sale.id)).scalars().all()
    from ..models import Customer
    customer = db.get(Customer, sale.customer_id) if sale.customer_id else None
    orig_sale = db.get(Sale, sale.ref_sale_id) if sale.ref_sale_id else None
    from ..services.india import words_inr as number_to_words
    pname_map = {p.id: p.name for p in db.execute(select(Product)).scalars()}
    return render(request, "receipt.html", {
        "user": user, "sale": sale, "lines": lines, "payments": pays,
        "customer": customer, "orig_sale": orig_sale, "pname_map": pname_map,
        "total_words": "Rupees " + number_to_words(sale.total) + " Only",
        "page_title": f"Receipt {sale.number}",
    })


@router.get("/pos/invoice/{sale_id}")
def tax_invoice(sale_id: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Doc-style A4 tax invoice: PARTICULARS/barcode, HSN, L-R/SPH/CYL/AXIS/+ADD
    columns — mirrors the purchase invoice sheet for the sales side."""
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404)
    lines = db.execute(select(SaleLine).where(SaleLine.sale_id == sale.id)).scalars().all()
    pays = db.execute(select(Payment).where(Payment.sale_id == sale.id)).scalars().all()
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    rows = []
    for i, l in enumerate(lines, 1):
        p = products.get(l.product_id)
        rows.append({"no": i, "l": l, "product": p,
                     "hsn": (p.hsn_code if p else "") or "",
                     "barcode": (p.barcode if p else "") or (l.note or ""),
                     "category": ((p.category.name if p and p.category else '') or '')})
    customer = db.get(Customer, sale.customer_id) if sale.customer_id else None
    from ..services.india import words_inr as number_to_words
    return render(request, "sale_invoice_print.html", {
        "user": user, "sale": sale, "rows": rows, "payments": pays,
        "customer": customer,
        "paid_amount": round(sum(p.amount for p in pays if p.method != "credit"), 2),
        "total_words": "Rupees " + number_to_words(sale.total) + " Only",
        "page_title": f"Tax Invoice {sale.number}",
    })


@router.post("/pos/refund/{sale_id}")
def refund(sale_id: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    refund_sale = sales_svc.refund_sale(db, sale_id, user.id)
    db.commit()
    return redirect(f"/pos/receipt/{refund_sale.id}")


# ---------------------------------------------------------------- shifts
@router.post("/pos/shift/open")
async def shift_open(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    form = await request.form()
    sh = sales_svc.open_shift(db, shop_id=1, cashier_id=user.id, opening_float=float(form.get("float", 0) or 0))
    db.commit()
    return redirect("/pos")


@router.post("/pos/shift/close")
async def shift_close(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    form = await request.form()
    sh = db.execute(select(Shift).where(Shift.status == "open").order_by(Shift.id.desc()).limit(1)).scalar_one_or_none()
    if sh:
        sales_svc.close_shift(db, sh.id, float(form.get("counted", 0) or 0))
        db.commit()
    return redirect("/pos")


# ---------------------------------------------------------------- search api
@router.get("/api/products/search")
def product_search(q: str = "", user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    stmt = select(Product).where(Product.active == True)  # noqa: E712
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Product.name.ilike(like), Product.sku.ilike(like),
                              Product.barcode.ilike(like)))
    rows = db.execute(stmt.order_by(Product.name).limit(20)).scalars().all()
    from ..web import _product_img
    from ..services.common import stock_map
    from ..services.phase7 import best_promotion_for
    qty = stock_map(db)
    out = []
    for p in rows:
        stock = round(qty.get(p.id, 0.0), 2)
        promo = best_promotion_for(db, p, 1)
        out.append({"id": p.id, "sku": p.sku, "name": p.name, "price": p.price,
                    "tax_rate": p.tax_rate, "kind": p.kind, "barcode": p.barcode,
                    "stock": stock, "unit": p.unit,
                    "track_serial": bool(p.track_serial),
                    "promo_off": promo["off"] if promo else 0.0,
                    "img": _product_img(p.sku, p.kind)})
    return out
