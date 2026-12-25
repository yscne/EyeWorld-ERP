"""Point of Sale: fast product search, cart, payment, receipt."""
from __future__ import annotations

import json
import math
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Brand, Customer, Freelancer, Payment, Product, Sale, SaleLine, SalesOrder, Serial, Shift, Shop, Staff, StockMove
from ..services import customers as cust_svc, discounts, pricing
from ..services import sales as sales_svc
from ..services.accounting import current_shift
from ..web import (render, redirect, parse_lines_json, selling_shops,
                   current_shop_id, posted_shop_id, require_shop)

router = APIRouter()


QUICK_TILES = 12


@router.get("/pos")
def pos_home(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session), customer_id: int = 0, closed: int = 0):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403, "no POS permission")
    shops = selling_shops(db, user)
    shifts = {s.id: current_shift(db, s.id) for s in shops}
    done = db.get(Shift, closed) if closed else None      # the shift just closed
    if done is not None and (done.status != "closed" or done.shop_id not in shifts):
        done = None
    # Only the quick-add tiles are sent with the page; everything else is
    # found by typing (products) or by the customer box (customers), so the
    # till opens fast however big the catalogue and customer list get.
    products = db.execute(select(Product).where(Product.active == True)  # noqa: E712
                          .order_by(Product.name).limit(QUICK_TILES)).scalars().all()
    cust = db.get(Customer, customer_id) if customer_id else None
    if cust is not None and not cust.active:
        cust = None
    promoters = db.execute(
        select(Freelancer).where(Freelancer.active == True)  # noqa: E712
        .order_by(Freelancer.name)).scalars().all()
    from ..services.common import stock_by_shop
    tile_ids = {p.id for p in products}
    from ..services.reservations import held
    holds = held(db)
    stock = {sid: {pid: q - holds.get((sid, pid), 0.0) for pid, q in by_pid.items() if pid in tile_ids}
             for sid, by_pid in stock_by_shop(db, [s.id for s in shops]).items()}
    return render(request, "pos.html", {
        "user": user, "products": products,
        "cust": ({"id": cust.id, "name": cust.name, "phone": cust.phone or "",
                  "pts": int(cust.loyalty_points or 0)} if cust else None),
        **sales_svc.sale_team(db), "promoters": promoters,
        "disc_limit": discounts.limit_for(user),
        "shops": shops, "shop_id": current_shop_id(request, shops),
        "stock": stock,
        "services": [p.id for p in products if p.kind == "service"],
        "shifts": {sid: {"id": sh.id, "float": sh.opening_float} for sid, sh in shifts.items() if sh},
        "closed": done,
        "cash_diff": round((done.counted_cash or 0) - (done.expected_cash or 0), 2) if done else 0,
        **_bill_head(db, shops),
        "page_title": "Point of Sale",
    })


def _bill_head(db: Session, shops) -> dict:
    """Today's date and the number the next bill gets on this computer."""
    from datetime import datetime as _dt
    from ..services.common import next_number
    from ..services.sales import _branch_code
    return {"today": _dt.now().strftime("%d/%m/%Y"),
            "next_bill": next_number(db, Sale, _branch_code(db).upper(), tag=False)}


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
    shop_id = posted_shop_id(request, db, user, payload.get("shop_id"))
    _not_held(db, shop_id, items)
    # Every sale belongs to a till shift, so the cash count at close adds up.
    if current_shift(db, shop_id) is None:
        raise HTTPException(409, "No shift is open for this shop. Open a shift on the "
                                 "Point of Sale screen, then check out again.")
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
                cust_svc.holder_patient(db, cust)
                customer_id = cust.id
    disc_amt = float(payload.get("discount", 0) or 0)
    try:
        for it in items:
            it["unit_price"] = discounts.fixed_rate(db.get(Product, int(it.get("product_id") or 0)), it.get("unit_price"))
    except (ValueError, TypeError) as e:
        db.rollback()
        raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")
    try:
        # loyalty points are the customer's own money, so they are added after this
        discounts.use_cart_approval(db, shop_id=shop_id, items=items, bill_discount=disc_amt, user=user)
        seller_id = sales_svc.staff_pick(db, payload.get("seller_id"))
        consultant_id = sales_svc.staff_pick(db, payload.get("consultant_id"))
    except ValueError as e:
        db.rollback()
        raise HTTPException(403, str(e)[:1].upper() + str(e)[1:] + ".")
    redeem_pts = int(payload.get("redeem_points", 0) or 0)
    redeem_used = 0
    if redeem_pts > 0:
        from ..services import node
        node.require_main("Spending loyalty points")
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
        seller_id=seller_id, consultant_id=consultant_id,
        freelancer_id=payload.get("freelancer_id") or None,
    )
    if redeem_used > 0 and sale.customer_id:
        from ..services.clinical import redeem_loyalty
        redeem_loyalty(db, sale.customer_id, redeem_used, sale=sale, shop_id=sale.shop_id)
    shift = current_shift(db, shop_id)
    sales_svc.attach_shift(db, sale, shift.id if shift else None)
    from ..services import visits
    visits.sold(db, sale.customer_id, sale.shop_id)
    db.commit()
    return redirect(f"/pos/receipt/{sale.id}")


def _not_held(db: Session, shop_id: int, items: list) -> None:
    """The till cannot sell stock held for a customer's sales order, or stock already sent to another shop."""
    from ..services.common import on_shelf
    from ..services.reservations import held, holders
    from ..services.stock_requests import in_transit_out
    holds, away = held(db, shop_id), in_transit_out(db, shop_id)
    if not holds and not away:
        return
    want: dict[int, float] = {}
    for it in items:
        try:
            pid, q = int(it.get("product_id") or 0), float(it.get("qty") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        want[pid] = want.get(pid, 0.0) + q
    have = on_shelf(db, shop_id)
    for pid, q in want.items():
        h, sent = holds.get(pid, 0.0), away.get(pid, 0.0)
        if h <= 1e-9 and sent > 1e-9 and q > have.get(pid, 0.0) + 1e-6:
            p = db.get(Product, pid)
            raise HTTPException(409, f"{p.name if p else pid}: {sent:g} from this shop {'is' if sent == 1 else 'are'} already on the "
                                     f"way to another shop, so only {max(have.get(pid, 0.0), 0.0):g} can be sold here.")
        if h > 1e-9 and q > have.get(pid, 0.0) - h + 1e-6:
            p = db.get(Product, pid)
            free = max(have.get(pid, 0.0) - h, 0.0)
            raise HTTPException(409, f"{p.name if p else pid}: {h:g} in this shop {'is' if h == 1 else 'are'} held for "
                                     f"sales order {', '.join(holders(db, shop_id, pid))}, so only {free:g} can be sold. "
                                     "Deliver it on the order, or pick another piece.")


@router.post("/api/pos/discount-approval")
async def pos_ask_discount(request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    """The till asks for a discount above the cashier's limit."""
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403, "no POS permission")
    try:
        payload = await request.json()
        shop_id = posted_shop_id(request, db, user, payload.get("shop_id"))
        req = discounts.ask_for_cart(db, shop_id=shop_id, items=payload.get("items") or [],
                                     bill_discount=float(payload.get("discount") or 0), user=user)
    except (ValueError, TypeError, AttributeError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.commit()
    return {"id": req.id, "status": req.status, "pct": req.amount,
            "who": discounts.APPROVER_NAME[discounts.approver(req.amount)]}


@router.get("/api/pos/discount-approval/{rid}")
def pos_discount_answer(rid: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..models import ApprovalRequest
    req = db.get(ApprovalRequest, rid)
    if not req or req.requested_by != user.id:
        raise HTTPException(404)
    return {"status": req.status}


def _hsn_of(db: Session, lines) -> dict[int, str]:
    """HSN/SAC printed for each sale line: the one it was billed with, or for
    bills from before that was kept, the product's."""
    from ..services.tax_categories import Lookup
    look = Lookup(db)
    return {l.id: l.hsn_code or look.hsn(db.get(Product, l.product_id)) for l in lines}


def _bill_people(db: Session, sale: Sale) -> dict:
    """Who the bill is for and who served them."""
    from ..models import Patient, SalesOrder, User
    order = db.get(SalesOrder, sale.order_id) if sale.order_id else None
    patient = db.get(Patient, order.patient_id) if order and order.patient_id else None
    if patient is None and sale.customer_id:
        patient = db.execute(select(Patient).where(Patient.customer_id == sale.customer_id, Patient.relation == "self",
                                                   Patient.active == True).limit(1)).scalar_one_or_none()  # noqa: E712
    st = db.get(Staff, sale.seller_id) if sale.seller_id else None
    by = db.get(User, sale.cashier_id) if sale.cashier_id else None
    return {"order": order, "patient": patient,
            "seller_name": (order.seller_name if order else "") or (st.name if st else ""),
            "billed_by": (order.billed_by if order else "") or (by.full_name or by.username if by else ""),
            "consultant": db.get(Staff, sale.consultant_id) if sale.consultant_id else None}


def _item_labels(db: Session, product_ids) -> dict[int, str]:
    """Printed item name: brand + product name. Imported frames are often
    named by model code only (e.g. "0OX 8052 0457"), so the brand is what
    tells the customer what they bought."""
    ids = {i for i in product_ids if i}
    if not ids:
        return {}
    out = {}
    for p, brand in db.execute(
            select(Product, Brand.name).outerjoin(Brand, Brand.id == Product.brand_id)
            .where(Product.id.in_(ids))).all():
        name = (p.name or "").strip()
        b = (brand or "").strip()
        out[p.id] = f"{b} {name}".strip() if b and not name.lower().startswith(b.lower()) else name
    return out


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
    from ..services.india import hsn_summary, split_gst, words_inr
    from ..services.orders import sale_due
    pname_map = _item_labels(db, [l.product_id for l in lines])
    shop = db.get(Shop, sale.shop_id)
    gross = round(sum((l.qty or 0) * (l.unit_price or 0) for l in lines), 2)
    seller_state = (shop.state if shop else "") or "Kerala"
    buyer_state = (getattr(customer, "state", "") or "") if customer else ""
    gst = split_gst(sale.tax or 0, seller_state, buyer_state or seller_state)
    hsn_of = _hsn_of(db, lines)
    paid = round(sum(p.amount for p in pays if p.method != "credit"), 2)
    due = sale_due(db, sale)
    advance_used = (round(max((sale.total or 0) - due - paid, 0), 2)
                    if sale.status == "completed" and not sale.ref_sale_id else 0)
    return render(request, "receipt.html", {
        "user": user, "sale": sale, "lines": lines, "payments": pays,
        "customer": customer, "orig_sale": orig_sale, "pname_map": pname_map,
        "shop": shop,
        "gross": gross, "disc_total": pricing.discount_given(lines, sale.subtotal),
        "gst": gst, "hsn_of": hsn_of, "hsn_rows": hsn_summary(lines, gst["intra"], lambda l: hsn_of[l.id]),
        **_bill_people(db, sale),
        # what advances covered is neither a payment here nor still owed
        "advance_used": advance_used, "balance": due,
        "total_words": words_inr(sale.total or 0),
        "page_title": f"Receipt {sale.number}",
    })


def _printed_code(db: Session, sale: Sale, shop, p: Product | None) -> str:
    """The item's barcode; for a lens made to order, its lens code."""
    from ..models import SalesOrderLine
    from ..services.barcodes import code_for, is_one_off
    if p is None:
        return ""
    if not is_one_off(p):
        return code_for(shop, p)
    return db.execute(select(SalesOrderLine.barcode).where(
        SalesOrderLine.order_id == (sale.order_id or 0), SalesOrderLine.product_id == p.id)).scalars().first() or ""


@router.get("/pos/invoice/{sale_id}")
def tax_invoice(sale_id: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Doc-style A5 tax invoice: PARTICULARS/barcode, HSN, L-R/SPH/CYL/AXIS/+ADD
    columns — mirrors the purchase invoice sheet for the sales side."""
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404)
    lines = db.execute(select(SaleLine).where(SaleLine.sale_id == sale.id)).scalars().all()
    pays = db.execute(select(Payment).where(Payment.sale_id == sale.id)).scalars().all()
    products = {p.id: p for p in db.execute(
        select(Product).where(Product.id.in_({l.product_id for l in lines}))).scalars()}
    labels = _item_labels(db, products)
    hsn_of = _hsn_of(db, lines)
    shop = db.get(Shop, sale.shop_id)
    rows = []
    for i, l in enumerate(lines, 1):
        p = products.get(l.product_id)
        rows.append({"no": i, "l": l, "product": p, "label": labels.get(l.product_id, ""),
                     "hsn": hsn_of[l.id],
                     "code": _printed_code(db, sale, shop, p),
                     "category": ((p.category.name if p and p.category else '') or '')})
    customer = db.get(Customer, sale.customer_id) if sale.customer_id else None
    from ..models import Prescription
    from ..services import bill_print
    from ..services.india import hsn_summary, split_gst, words_inr as number_to_words
    seller_state = (shop.state if shop else "") or "Kerala"
    buyer_state = (customer.state if customer else "") or seller_state
    gst = split_gst(sale.tax or 0, seller_state, buyer_state)
    from ..services.orders import sale_due
    return render(request, "sale_invoice_print.html", {
        "user": user, "sale": sale, "rows": rows, "payments": pays,
        "customer": customer,
        "paid_amount": round(sale.total - sale_due(db, sale), 2),
        "total_words": number_to_words(sale.total),
        "shop": shop, "gst": gst, "place_of_supply": buyer_state,
        "hsn_rows": hsn_summary(lines, gst["intra"], lambda l: hsn_of[l.id]),
        **_bill_people(db, sale),
        "boxes": bill_print.rx_boxes(lines, db.get(Prescription, sale.prescription_id) if sale.prescription_id else None),
        "gross": round(sum((l.qty or 0) * (l.unit_price or 0) for l in lines), 2),
        "disc_total": pricing.discount_given(lines, sale.subtotal),
        "page_title": f"Tax Invoice {sale.number}",
    })


@router.post("/pos/refund/{sale_id}")
def refund(sale_id: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404)
    require_shop(user, sale.shop_id)
    try:
        refund_sale = sales_svc.refund_sale(db, sale_id, user.id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/pos/receipt/{refund_sale.id}")


# ---------------------------------------------------------------- shifts
@router.post("/pos/shift/open")
async def shift_open(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    back = "/pos"
    if form.get("order_id"):
        oid = str(form["order_id"])
        order = db.get(SalesOrder, int(oid)) if oid.isdecimal() else None
        if not order or order.shop_id != shop_id:
            raise HTTPException(409, "Order does not belong to the selected shop.")
        back = f"/orders/{order.id}#payment"
    try:
        opening = float(form.get("float", 0) or 0)
        if not math.isfinite(opening) or opening < 0:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Enter a valid non-negative opening float.")
    try:
        sales_svc.open_shift(db, shop_id=shop_id, cashier_id=user.id, opening_float=opening)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    db.commit()
    return redirect(back)


@router.post("/pos/shift/close")
async def shift_close(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "pos"):
        raise HTTPException(403)
    form = await request.form()
    sh = current_shift(db, posted_shop_id(request, db, user, form.get("shop_id")))
    if sh:
        sales_svc.close_shift(db, sh.id, float(form.get("counted", 0) or 0))
        db.commit()
        return redirect(f"/pos?closed={sh.id}")
    return redirect("/pos")


# ---------------------------------------------------------------- search api
@router.get("/api/pos/stock")
def pos_stock(shop_id: int = 0, ids: str = "", order_id: int = 0, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session)):
    """Stock in one shop for the products already in the cart: {id: qty},
    with null for services (not stocked). Used when the shop is switched or a
    held cart is recalled."""
    try:
        pids = {int(x) for x in ids.split(",") if x.strip()}
    except ValueError:
        raise HTTPException(400, "ids must be product numbers")
    if not pids:
        return {}
    from ..services.common import free_stock
    qty = free_stock(db, shop_id or None, except_order=order_id or None)
    kinds = dict(db.execute(select(Product.id, Product.kind).where(Product.id.in_(pids))).all())
    return {pid: (None if kinds.get(pid) == "service" else round(qty.get(pid, 0.0), 2))
            for pid in pids if pid in kinds}


@router.get("/api/products/search")
def product_search(q: str = "", shop_id: int = 0, order_id: int = 0, limit: int = 20,
                   user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Products for the POS and the sales order: by a scanned code (one hit),
    else every word of q in the name, brand, model, colour or a code. Stock is
    what the shop can sell now (held stock taken off); in stock first."""
    from ..models import Brand
    from ..services import barcodes, discounts
    from ..services.tax_categories import Lookup
    q = (q or "").strip()
    stmt = select(Product).where(Product.active == True)  # noqa: E712
    hit = barcodes.resolve(db, q) if q else None
    scanned = hit is not None and hit.lens is None and hit.product is not None and hit.product.active
    from ..services.common import free_stock
    qty = free_stock(db, shop_id or None, except_order=order_id or None)
    if scanned:
        rows = [hit.product]        # a scanned code names one product
    else:
        for word in q.split()[:6]:
            like = f"%{word}%"
            brands = select(Brand.id).where(Brand.name.ilike(like))
            stmt = stmt.where(or_(Product.name.ilike(like), Product.sku.ilike(like),
                                  Product.barcode.ilike(like), Product.item_no.ilike(like),
                                  Product.model.ilike(like), Product.colour.ilike(like),
                                  Product.brand_id.in_(brands)))
        rows = db.execute(stmt.order_by(Product.name).limit(400)).scalars().all()
        # what the shop has comes first, then the rest by name
        rows.sort(key=lambda p: (p.kind != "service" and qty.get(p.id, 0.0) <= 0, p.name.lower()))
        rows = rows[:max(1, min(int(limit or 20), 50))]
    here = db.get(Shop, shop_id) if shop_id else None
    from ..web import _product_img
    from ..services.phase7 import best_promotion_for
    look = Lookup(db)
    out = []
    for p in rows:
        stock = round(qty.get(p.id, 0.0), 2)
        promo = best_promotion_for(db, p, shop_id or None)
        cat = look.category(p)
        out.append({"id": p.id, "sku": p.sku, "name": p.name, "price": p.price,
                    "tax_rate": p.tax_rate, "kind": p.kind, "barcode": barcodes.code_for(here, p),
                    "brand": p.brand.name if p.brand else "", "model": p.model or "",
                    "colour": p.colour or "", "size": p.size or "",
                    "cat": cat.id if cat else 0, "cat_name": cat.name if cat else "",
                    "power": look.has_power(p), "exact": scanned,
                    "stock": None if p.kind == "service" else stock, "unit": p.unit,
                    "track_serial": bool(p.track_serial),
                    "promo_off": promo["off"] if promo else 0.0,
                    "offer": round(max((p.price or 0.0) - discounts.promo_off(db, p, shop_id or None), 0.0), 2),
                    "img": _product_img(p.sku, p.kind)})
    return out
