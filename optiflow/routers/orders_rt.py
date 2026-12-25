"""Sales orders & customer advances (order lifecycle + deposit ledger)."""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Customer, MessageLog, Product, Quotation, QuotationLine, SalesOrder,
                      SalesOrderLine, Sale, CustomerAdvance, Payment, POLine, Shop, Supplier, Transfer)
from ..services import customers as cust_svc
from ..services import notices as notices_svc
from ..services import discounts
from ..services import orders as order_svc
from ..services import sales as sales_svc
from ..services import tax_categories, special_orders
from ..services.common import on_shelf
from ..web import (render, redirect, parse_date, selling_shops,
                   current_shop_id, may_use_shop, posted_shop_id, require_shop)

router = APIRouter()


def _order_to_change(db: Session, user, order_id: int) -> SalesOrder:
    """The order, provided this user may make changes in its shop."""
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    require_shop(user, order.shop_id)
    return order


# ------------------------------------------------------- print / export
def _doc_workbook(title: str, doc, lines, cust) -> "object":
    """Shared openpyxl builder for sales orders and quotations."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    buf = io.BytesIO()
    wb = Workbook()
    ws = wb.active
    ws.title = title
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(color="FFFFFF", bold=True)
    ws.append([f"{title}: {doc.number or doc.id}"])
    ws.append([f"Date: {doc.order_date.strftime('%d/%m/%Y') if getattr(doc, 'order_date', None) else doc.created_at.strftime('%d/%m/%Y')}"])
    ws.append([f"Customer: {(cust.code + ' — ' if cust and cust.code else '') + (cust.name if cust else 'Walk-in')}"])
    ws.append([f"Customer ID: {cust.id if cust else '-'}"])
    ws.append([f"Status: {doc.status}"])
    ws.append([])
    cols = ["#", "Item", "Qty", "Unit price", "Tax %", "Line total"]
    ws.append(cols)
    for c in ws[ws.max_row]:
        c.fill, c.font = head_fill, head_font
    for i, l in enumerate(lines, 1):
        unit_p = getattr(l, "unit_price", getattr(l, "price", 0.0)) or 0.0
        tax_pct = round(l.tax_rate * 100, 2) if (l.tax_rate and l.tax_rate <= 1.0) else (l.tax_rate or 0)
        ws.append([i, l.description, l.qty, unit_p, tax_pct,
                   round(l.qty * unit_p - (getattr(l, "discount", 0) or 0), 2)])
    ws.append([])
    ws.append(["", "", "", "", "Taxable value", round(doc.subtotal or 0, 2)])
    ws.append(["", "", "", "", "GST", round(doc.tax or 0, 2)])
    ws.append(["", "", "", "", "TOTAL", round(doc.total or 0, 2)])
    for col, w in zip("ABCDEF", [5, 46, 8, 12, 8, 13]):
        ws.column_dimensions[col].width = w
    for label, text in (("Salesman:", getattr(doc, "seller_name", "")), ("Billed by:", getattr(doc, "billed_by", "")),
                        ("Remarks:", getattr(doc, "remarks", "")), ("Note:", getattr(doc, "note", ""))):
        if text:
            ws.append([])
            ws.append([label, text])
    wb.save(buf)
    buf.seek(0)
    return buf


def _xlsx_response(buf, filename: str):
    from fastapi.responses import StreamingResponse
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/orders/{order_id}/print")
def order_print(order_id: int, request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session), next: str = ""):
    """The order as a bill: the customer's copy and the shop's work order.
    next=new prints it at once and goes on to a new sales order."""
    from ..models import Patient, Staff
    from ..services import bill_print
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    return render(request, "order_print.html", {
        "user": user, "order": order, **bill_print.order_bill(db, order),
        "patient": db.get(Patient, order.patient_id) if order.patient_id else None,
        "seller": _seller_name(db, order),
        "consultant": db.get(Staff, order.consultant_id) if order.consultant_id else None,
        "go_new": next == "new", "page_title": f"Print {order.number}"})


@router.get("/orders/{order_id}/export.xlsx")
def order_export(order_id: int, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    lines = db.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order_id)).scalars().all()
    cust = db.get(Customer, order.customer_id) if order.customer_id else None
    buf = _doc_workbook("Sales Order", order, lines, cust)
    return _xlsx_response(buf, f"order-{order.number or order.id}.xlsx")


@router.get("/orders")
def orders_list(request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session),
                status: str = "", customer_id: int = 0,
                q: str = "", paid: str = ""):
    from ..models import CustomerAdvance
    stmt = select(SalesOrder).order_by(SalesOrder.id.desc()).limit(200)
    if status:
        stmt = stmt.where(SalesOrder.status == status)
    if customer_id:
        stmt = stmt.where(SalesOrder.customer_id == customer_id)
    rows = db.execute(stmt).scalars().all()
    if q:
        needle = q.strip().lower()
        cust_ids = set(db.execute(select(Customer.id).where(cust_svc.matches(q))).scalars()) if needle else set()
        rows = [o for o in rows
                if needle in (o.number or "").lower()
                or o.customer_id in cust_ids]
    # advance (partial payment) state per order
    adv_by_order: dict[int, float] = {}
    if rows:
        advs = db.execute(
            select(CustomerAdvance).where(
                CustomerAdvance.order_id.in_([o.id for o in rows]))).scalars().all()
        for a in advs:
            adv_by_order[a.order_id] = round(
                adv_by_order.get(a.order_id, 0.0) + a.amount - a.applied - a.refunded, 2)
    if paid == "yes":
        rows = [o for o in rows if adv_by_order.get(o.id, 0.0) > 0.009]
    elif paid == "no":
        rows = [o for o in rows if adv_by_order.get(o.id, 0.0) <= 0.009]
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    totals = {
        "open_value": round(sum(o.total for o in rows if o.status in ("open", "partial")), 2),
        "open_count": sum(1 for o in rows if o.status in ("open", "partial")),
        "completed": sum(1 for o in rows if o.status == "completed"),
        "advance_paid": round(sum(v for v in adv_by_order.values() if v > 0), 2),
        "part_paid": sum(1 for o in rows if adv_by_order.get(o.id, 0.0) > 0.009
                         and o.status in ("open", "partial")),
    }
    return render(request, "orders.html",
                  {"user": user, "rows": rows, "custs": custs, "totals": totals,
                   "shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
                   "adv_by_order": adv_by_order,
                   "details_todo": order_svc.details_to_fill(db, [o.id for o in rows]),
                   "f_status": status, "f_customer": customer_id,
                   "f_q": q, "f_paid": paid,
                   "page_title": "Sales Orders"})


@router.get("/orders/new")
def order_new(request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session),
              quotation_id: int = 0, customer_id: int = 0, prescription_id: int = 0, patient_id: int = 0,
              done: int = 0, receipt: int = 0):
    shops = selling_shops(db, user)
    prefill, quote = [], None
    if quotation_id:
        quote = db.get(Quotation, quotation_id)
    if quote:
        qlines = db.execute(select(QuotationLine).where(
            QuotationLine.quotation_id == quote.id)).scalars().all()
        prefill = [{"product_id": ql.product_id or 0, "description": ql.description,
                    "qty": ql.qty, "unit_price": ql.price, "discount": ql.discount, "tax_rate": ql.tax_rate,
                    "incl_tax": bool(ql.incl_tax),
                    "rx_eye": ql.rx_eye, "rx_sph": ql.rx_sph, "rx_cyl": ql.rx_cyl,
                    "rx_axis": ql.rx_axis, "rx_add": ql.rx_add}
                   for ql in qlines]
    cid = customer_id or (quote.customer_id if quote else 0)
    if prescription_id and not cid:
        from ..models import Prescription
        rx = db.get(Prescription, prescription_id)
        cid = rx.customer_id if rx else 0
    rx_patient = patient_id or None
    if prescription_id:
        from ..models import Prescription
        rx = db.get(Prescription, prescription_id)
        rx_patient = rx.patient_id if rx and rx.customer_id == cid else None
    cust = db.get(Customer, cid) if cid else None
    shop_id = quote.shop_id if quote and quote.shop_id in [s.id for s in shops] \
        else current_shop_id(request, shops)
    return _order_form(request, user, db, shops=shops, quote=quote, prefill=prefill,
                       cust=cust, shop_id=shop_id, rx_pick=prescription_id,
                       rx_patient=rx_patient, **_just_done(db, user, done, receipt))


def _just_done(db: Session, user, order_id: int, adv_id: int) -> dict:
    """The order whose paper was just printed, to print again or open from the new one."""
    order = db.get(SalesOrder, order_id) if order_id else None
    adv = db.get(CustomerAdvance, adv_id) if adv_id else None
    order = order if order and may_use_shop(user, order.shop_id) else None
    adv = adv if adv and may_use_shop(user, adv.shop_id) else None
    who = (order or adv).customer_id if order or adv else None
    return {"done": order, "done_receipt": adv.id if adv else 0, "done_cust": db.get(Customer, who) if who else None}


def _line_products(db: Session, ids, shop_id: int, order_id: int | None = None) -> dict:
    """What the bill needs of the products already on it (an edited order, a
    quotation): the rest is found by the search box as the bill is made."""
    from ..services.barcodes import code_for
    from ..services.common import free_stock
    look = tax_categories.Lookup(db)
    ids = {int(i) for i in ids if i}
    qty = free_stock(db, shop_id, except_order=order_id) if ids else {}
    out = {}
    for p in db.execute(select(Product).where(Product.id.in_(ids))).scalars() if ids else ():
        cat = look.category(p)
        out[p.id] = {"id": p.id, "name": p.name, "kind": p.kind,
                     "price": round(p.price or 0.0, 2), "tax": p.tax_rate or 0.0,
                     "brand": p.brand.name if p.brand else "", "model": p.model or "",
                     "colour": p.colour or "", "size": p.size or "",
                     "barcode": "" if (p.sku or "").startswith("SO-") else code_for(None, p),
                     "cat": cat.id if cat else 0, "power": look.has_power(p),
                     "stock": None if p.kind == "service" else round(qty.get(p.id, 0.0), 2),
                     "offer": round(max((p.price or 0.0) - discounts.promo_off(db, p, shop_id), 0.0), 2)}
    return out


def _seller_name(db: Session, doc) -> str:
    """The salesman's name as typed on the order, else the staff member picked."""
    if doc is None:
        return ""
    from ..models import Staff
    st = db.get(Staff, doc.seller_id) if doc.seller_id else None
    return getattr(doc, "seller_name", "") or (st.name if st else "")


def _staff_names(db: Session) -> list[str]:
    from ..models import Staff
    return sorted(set(db.execute(select(Staff.name).where(Staff.active == True)).scalars()))  # noqa: E712


def _order_form(request: Request, user, db: Session, *, shops, quote, prefill, cust,
                shop_id, rx_pick, rx_patient, edit_order=None, done=None, done_receipt=0, done_cust=None):
    """The order form, new or editing a saved order: a bill. Items are found
    by the search box under the last line, not sent with the page."""
    look = tax_categories.Lookup(db)
    prods = _line_products(db, [ln.get("product_id") for ln in prefill], shop_id,
                           edit_order.id if edit_order else None)
    from ..models import Brand
    fmt = lambda d: d.strftime("%Y-%m-%d") if d else ""  # noqa: E731
    return render(request, "order_new.html",
                  {"user": user, "prods": prods, "quote": quote, "prefill": prefill,
                   "done": done, "done_receipt": done_receipt, "done_cust": done_cust,
                   "brand_names": list(db.execute(select(Brand.name).where(Brand.active == True)  # noqa: E712
                                                  .order_by(Brand.name)).scalars()),
                   "paid_before": order_svc.order_money(db, edit_order)["paid"] if edit_order else 0,
                   # the item types a line can be: frame, sunglass, lens…
                   "types": [{"id": c.id, "tax": look.tax(c), "name": c.name, "power": bool(c.has_power), "kind": c.kind}
                             for c in look.active if c.kind],
                   **sales_svc.sale_team(db),
                   "staff_names": _staff_names(db),
                   "seller_name": _seller_name(db, edit_order or quote),
                   "billed_by": (edit_order.billed_by if edit_order else "") or user.full_name or user.username,
                   "consultant_id": edit_order.consultant_id if edit_order else None,
                   "disc_limit": discounts.limit_for(user),
                   "shops": shops, "shop_id": shop_id, "shop_form": "orderForm",
                   "cust": cust,
                   "cust_json": {"id": cust.id, "name": cust.name, "phone": cust.phone,
                                 "place": cust.place,
                                 "patients": cust_svc.patient_list(db, cust)} if cust else None,
                   "next_no": {s.id: order_svc.next_order_number(db, s.id) for s in shops},
                   "today": datetime.now().strftime("%Y-%m-%d"),
                   "today_dmy": datetime.now().strftime("%d/%m/%Y"),
                   "rx_pick": rx_pick, "rx_patient": rx_patient,
                   "edit_order": edit_order,
                   "ord_date": fmt(edit_order.order_date) if edit_order else "",
                   "exp_date": fmt(edit_order.expected_date) if edit_order else None,
                   "page_title": "Edit " + edit_order.number if edit_order else "New Sales Order"})


@router.get("/orders/{order_id}/edit")
def order_edit(order_id: int, request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    order = _order_to_change(db, user, order_id)
    why = order_svc.edit_block(db, order)
    if why:
        raise HTTPException(409, f"This order cannot be edited: {why}.")
    lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)
                       .order_by(SalesOrderLine.id)).scalars().all()
    prefill = [{"product_id": l.product_id, "description": l.description, "qty": l.qty,
                "unit_price": l.unit_price, "tax_rate": l.tax_rate, "discount": l.discount,
                "special": json.loads(l.special_details) if l.special_details else None,
                "incl_tax": bool(l.incl_tax),
                "disc_pct": l.disc_pct or 0, "barcode": l.barcode, "force_order": bool(l.force_order),
                "rx_eye": l.rx_eye, "rx_sph": l.rx_sph, "rx_cyl": l.rx_cyl, "rx_axis": l.rx_axis,
                "rx_add": l.rx_add, "rx_pd": l.rx_pd,
                "keep": {"brand": l.brand, "model": l.model, "colour": l.colour, "size": l.size}}
               for l in lines]
    cust = db.get(Customer, order.customer_id) if order.customer_id else None
    shops = [s for s in selling_shops(db, user) if s.id == order.shop_id] or selling_shops(db, user)
    return _order_form(request, user, db, shops=shops, quote=None, prefill=prefill, cust=cust,
                       shop_id=order.shop_id, rx_pick=order.prescription_id or 0,
                       rx_patient=order.patient_id, edit_order=order)


@router.post("/orders/{order_id}/edit")
async def order_update(order_id: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    try:
        lines = json.loads(form.get("lines") or "[]")
    except json.JSONDecodeError:
        lines = []
    if not isinstance(lines, list):
        lines = []
    try:
        exp_raw = str(form.get("expected_date") or "").strip()
        ord_raw = str(form.get("order_date") or "").strip()
        exp_dt = parse_date(exp_raw) if exp_raw else None
        ord_dt = parse_date(ord_raw) if ord_raw else None
    except ValueError:
        raise HTTPException(400, "enter the dates as dd/mm/yyyy")
    customer_id = int(form.get("customer_id", 0) or 0) or None
    try:
        rx_id = int(form.get("prescription_id", 0) or 0) or None
    except ValueError:
        rx_id = None
    try:
        if not customer_id:
            cust = cust_svc.find_or_create(db, name=form.get("customer_name", ""),
                                           phone=form.get("customer_phone", ""),
                                           place=form.get("customer_place", ""),
                                           **_typed_details(form))
            customer_id = cust.id if cust else None
        cust = db.get(Customer, customer_id) if customer_id else None
        if customer_id and not cust:
            raise ValueError("that customer is no longer on file — pick them again")
        cust_svc.set_place(db, cust, form.get("customer_place", ""))
        patient = cust_svc.resolve_patient(db, cust, form.get("patient_id"))
        order_svc.update_sales_order(
            db, order, lines=lines, user_id=user.id, customer_id=customer_id,
            expected_date=exp_dt, order_date=ord_dt, prescription_id=rx_id,
            patient_id=patient.id if patient else None, user=user,
            **_people(db, form),
            consultant_id=sales_svc.staff_pick(db, form.get("consultant_id")),
            own_frame=bool(form.get("own_frame")), own_frame_details=form.get("own_frame_details", ""))
        from ..services import stock_requests as req_svc
        req_svc.request_for_order(db, order, user.id)
        adv = _take_payments(db, order, form, user)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(_after_save(db, order, adv))


def _people(db: Session, form) -> dict:
    """Salesman, billed by and the note, as typed at the foot of the bill."""
    out = {k: str(form[k]) for k in ("seller_name", "billed_by", "remarks") if k in form}
    # a name on the staff list also counts for that person
    out["seller_id"] = (sales_svc.staff_named(db, out["seller_name"]) if "seller_name" in out
                        else sales_svc.staff_pick(db, form.get("seller_id")))
    return out


def _take_payments(db: Session, order: SalesOrder, form, user):
    """Money taken on the bill itself: one amount per method (split payment).
    Returns the advance to print a receipt for, or None."""
    raw = form.get("payments") or ""
    if not raw:
        return None
    try:
        pays = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("the payment could not be read: enter it again")
    if not isinstance(pays, list):
        raise ValueError("the payment could not be read: enter it again")
    rows = []
    for p in pays:
        if not isinstance(p, dict):
            raise ValueError("the payment could not be read: enter it again")
        try:
            amount = round(float(p.get("amount") or 0), 2)
        except (TypeError, ValueError):
            raise ValueError("enter the payment amounts as numbers")
        if amount < 0:
            raise ValueError("a payment cannot be below 0")
        if amount > 0:
            rows.append((str(p.get("method") or "cash"), amount))
    if rows and not order.customer_id:
        raise ValueError("enter the customer's name and phone to take a payment on the order")
    if round(sum(a for _, a in rows), 2) > round(order.total or 0, 2) + 0.009:
        raise ValueError(f"the payment is more than the bill ({order.total:.2f})")
    taken = [order_svc.collect_on_order(db, order, amount=amount, method=method, user_id=user.id,
                                        note=f"{_ON_BILL}{order.number} ({method})") for method, amount in rows]
    return next((a for a in taken if a), None)


_ON_BILL = "Paid on "


def _taken_together(db: Session, adv) -> list:
    """The advances one receipt is for: a bill paid partly in cash and partly by
    card is one payment to the customer. Money taken later has its own receipt."""
    from datetime import timedelta
    if not adv.order_id or not (adv.note or "").startswith(_ON_BILL):
        return [adv]
    near = timedelta(seconds=5)
    return list(db.execute(select(CustomerAdvance).where(
        CustomerAdvance.order_id == adv.order_id, CustomerAdvance.note.startswith(_ON_BILL),
        CustomerAdvance.created_at.between(adv.created_at - near, adv.created_at + near))
        .order_by(CustomerAdvance.id)).scalars())


def _after_save(db: Session, order: SalesOrder, adv=None) -> str:
    """Open the order, with the receipt to print when money was taken; on its
    details form when a special order line needs them."""
    receipt = f"receipt={adv.id}" if adv else ""
    if order_svc.details_to_fill(db, [order.id]):
        return f"/orders/{order.id}?details=1{'&' + receipt if receipt else ''}#special"
    return f"/orders/{order.id}{'?' + receipt if receipt else ''}"


@router.post("/orders/new")
async def order_create(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    form = await request.form()
    try:
        lines = json.loads(form.get("lines") or "[]")
    except json.JSONDecodeError:
        lines = []
    if not isinstance(lines, list):
        lines = []
    qid = int(form.get("quotation_id", 0) or 0) or None
    from ..models import Quotation
    if qid and not db.get(Quotation, qid):
        qid = None
    from ..web import parse_date
    exp_raw = str(form.get("expected_date") or "").strip()
    exp_dt = parse_date(exp_raw) if exp_raw else None
    ord_raw = str(form.get("order_date") or "").strip()
    try:
        ord_dt = parse_date(ord_raw) if ord_raw else None
    except ValueError:
        raise HTTPException(400, "enter the order date as dd/mm/yyyy")
    customer_id = int(form.get("customer_id", 0) or 0) or None
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    try:
        rx_id = int(form.get("prescription_id", 0) or 0) or None
    except ValueError:
        rx_id = None
    lab_name = (str(form.get("lab_name") or "").strip() or "in-store") \
        if form.get("lab_job") else None
    try:
        if not customer_id:
            # typed in on the order itself: reuse by phone or register them now
            cust = cust_svc.find_or_create(db, name=form.get("customer_name", ""),
                                           phone=form.get("customer_phone", ""),
                                           place=form.get("customer_place", ""),
                                           **_typed_details(form))
            customer_id = cust.id if cust else None
        cust = db.get(Customer, customer_id) if customer_id else None
        if customer_id and not cust:
            raise ValueError("that customer is no longer on file — pick them again")
        cust_svc.set_place(db, cust, form.get("customer_place", ""))
        patient = cust_svc.resolve_patient(db, cust, form.get("patient_id"))
        order = order_svc.create_sales_order(
            db, shop_id=shop_id, customer_id=customer_id,
            lines=lines, user_id=user.id, quotation_id=qid,
            expected_date=exp_dt,
            discount=float(form.get("discount", 0) or 0),
            note=form.get("note", ""),
            prescription_id=rx_id, lab_name=lab_name,
            order_date=ord_dt, patient_id=patient.id if patient else None, user=user,
            **_people(db, form),
            consultant_id=sales_svc.staff_pick(db, form.get("consultant_id")),
            own_frame=bool(form.get("own_frame")), own_frame_details=form.get("own_frame_details", ""),
        )
        # whatever the shop cannot fill from its shelf goes to the head office
        from ..services import stock_requests as req_svc
        req_svc.request_for_order(db, order, user.id)
        adv = _take_payments(db, order, form, user)
    except ValueError as e:
        db.rollback()  # a rejected order must not leave a new customer behind
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(_after_save(db, order, adv))


def _flow_context(db: Session, order: SalesOrder, lab_job) -> dict:
    """Where the order is between the shop, head office and the lab."""
    import json as _json
    from ..services import quality, reservations, workflow
    from ..services import stock_requests as req_svc
    holds = []
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    for r in reservations.of_order(db, order.id):
        p = db.get(Product, r.product_id)
        holds.append({"product": p, "qty": r.qty, "shop": shops.get(r.shop_id)})
    frame_here = any(h["shop"] and h["shop"].id == order.shop_id and h["product"] and h["product"].kind == "frame"
                     for h in holds)
    # the lenses come to head office: the frame can join them there
    via_ho = any(r.status in ("ordered", "at_ho") and r.po_id and not req_svc.draft_of(db, r)
                 for r in req_svc.for_order(db, order.id)) or bool(
        lab_job and lab_job.lab_shop_id)
    checks = []
    for qc in quality.history(db, order.id):
        try:
            bad = _json.loads(qc.measured_rx_json or "{}").get("out_of_tolerance") or []
        except ValueError:
            bad = []
        checks.append({"qc": qc, "bad": bad})
    fitting_sent = db.execute(select(Transfer).where(
        Transfer.order_id == order.id, Transfer.from_shop == order.shop_id)).scalars().first()
    from ..services import aftercare
    care = None
    if order.status == "completed" and order.delivered_at:
        care = {"window": aftercare.window(order), "remakes": aftercare.remakes(db, order),
                "new_power": aftercare.new_power(db, order) if not any(
                    r.remake_type == "doctor_remake" for r in aftercare.remakes(db, order)) else None,
                "waiting": next((v for v in aftercare.rechecks(db, order) if v.stage in ("test", "doctor")), None)}
    return {"aftercare": care, "remake_kinds": aftercare.KINDS,
            "parent_order": db.get(SalesOrder, order.parent_order_id) if order.parent_order_id else None,
            "cancel_needs_ok": order.status in ("open", "partial") and aftercare.needs_approval(db, order),
            "stages": workflow.STAGES, "stage_labels": workflow.LABELS, "stage_short": workflow.SHORT,
            "holds": holds, "parcels": quality.parcels(db, order), "qc_rows": checks,
            # only until the lab starts on the lenses
            "can_send_frame": order.status in ("open", "partial") and frame_here and via_ho and not fitting_sent
            and order.workflow_stage in ("submitted_to_ho", "sourcing", "inward_qc", "sent_to_lab")
            and not (lab_job and lab_job.status not in ("ordered", "cancelled")),
            "fitting_sent": fitting_sent,
            "going_back": __import__("optiflow.services.supply", fromlist=["x"]).return_parcel(db, order),
            "wa_ready": quality.whatsapp_link(db, order) if order.workflow_stage == "ready_for_pickup" else "",
            "ready_msgs": db.execute(select(func.count(MessageLog.id)).where(
                MessageLog.template_code == "order_ready",
                MessageLog.customer_id == (order.customer_id or 0))).scalar() or 0}


def _split_from(db: Session, order: SalesOrder):
    note = order.note or ""
    if not note.startswith("Split from "):
        return None
    return db.execute(select(SalesOrder).where(SalesOrder.number == note[11:])).scalars().first()


def _brand_names(db: Session) -> list[str]:
    from ..models import Brand
    return list(db.execute(select(Brand.name).where(Brand.active == True)  # noqa: E712
                           .order_by(Brand.name)).scalars())


def _specials(db: Session, order: SalesOrder, lines) -> list[dict]:
    """The order's special order lines, with the details still to fill."""
    from ..models import Prescription
    rx = db.get(Prescription, order.prescription_id) if order.prescription_id else None
    out = []
    for n, l in enumerate(sorted(lines, key=lambda l: l.id), 1):
        if not l.special_details:
            continue
        d = special_orders.details_of(l.special_details)
        missing = special_orders.missing(d) if d.get("incomplete") else []
        if d.get("incomplete") and d.get("kind") == "lens" and not d.get("ipd"):
            d["ipd"] = l.rx_pd or (f"{rx.pd:g}" if rx is not None and rx.pd else "")
        fields = special_orders.FIELDS.get(d.get("kind"), {})
        out.append({
            "line": l, "n": n, "brand": d.get("brand") or l.brand or "",
            "fields": [(k, label, d.get(k) or "", k in special_orders.NUMERIC)
                       for k, label in fields.items() if k != "name"],
            "notes": d.get("notes") or "",
            "missing": missing,
            "locked": order.status == "cancelled" and "the order is cancelled"
            or order_svc.special_locked(db, l),
            "summary": special_orders.summary(l.special_details),
        })
    return out


@router.post("/orders/{order_id}/lines/{line_id}/special")
async def order_special_save(order_id: int, line_id: int, request: Request,
                             user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """The special order details, filled after billing."""
    order = _order_to_change(db, user, order_id)
    form = dict(await request.form())
    paid = str(form.pop("receipt", "") or "")
    paid = f"receipt={paid}" if paid.isdigit() else ""
    try:
        order_svc.complete_special(db, order, line_id, {k: str(v) for k, v in form.items()})
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    left = any(s["missing"] for s in _specials(db, order, db.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order.id)).scalars().all()))
    if left:
        return redirect(f"/orders/{order.id}?details=1{'&' + paid if paid else ''}#special")
    return redirect(f"/orders/{order.id}" + (f"?{paid}" if paid else "#special"))


@router.get("/orders/{order_id}")
def order_view(order_id: int, request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session), receipt: int = 0):
    from ..models import CustomerAdvance
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    lines = db.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order_id)).scalars().all()
    cust = db.get(Customer, order.customer_id) if order.customer_id else None
    deliveries = db.execute(select(Sale).where(Sale.order_id == order_id)
                            .order_by(Sale.id)).scalars().all()
    advances = db.execute(select(CustomerAdvance)
                          .where(CustomerAdvance.order_id == order_id)
                          .order_by(CustomerAdvance.id)).scalars().all()
    just_paid = next((a for a in advances if a.id == receipt), None)
    money = order_svc.order_money(db, order)
    # every payment on this order: advances, and money paid on its invoices
    inv_no = {s.id: s.number for s in deliveries}
    payments = [{"at": a.created_at, "amount": a.amount, "method": a.method, "note": a.note,
                 "used": a.applied, "refunded": a.refunded, "adv_id": a.id,
                 "free": round(a.amount - a.applied - a.refunded, 2)} for a in advances]
    payments += [{"at": p.created_at, "amount": p.amount, "method": p.method,
                  "note": " · ".join(x for x in (f"Invoice {inv_no[p.sale_id]}", p.reference) if x),
                  "used": p.amount, "refunded": 0, "adv_id": None, "free": 0, "sale_id": p.sale_id}
                 for p in db.execute(select(Payment).where(
                     Payment.sale_id.in_(list(inv_no)), Payment.method != "credit")).scalars()]
    payments.sort(key=lambda p: p["at"] or datetime.min)
    # lines this shop does not hold enough of, so delivering can warn first
    free_here = on_shelf(db, order.shop_id)
    kinds = dict(db.execute(select(Product.id, Product.kind).where(
        Product.id.in_([l.product_id for l in lines]))).all())
    in_shop = {l.id: round(free_here.get(l.product_id, 0.0), 2) for l in lines
               if kinds.get(l.product_id, "service") != "service"}
    from ..models import Quotation
    quote = db.get(Quotation, order.quotation_id) if order.quotation_id else None
    from .. import auth as _auth
    from ..services import procurement
    po_links = []
    for po in procurement.linked_pos(db, order):
        if po.status == "cancelled" and not po.supplier_id:
            continue   # a withdrawn back-order draft
        pls = db.execute(select(POLine).where(POLine.po_id == po.id)).scalars().all()
        sup = db.get(Supplier, po.supplier_id)
        po_links.append({
            "po": po,
            "supplier": sup.name if sup else ("head office picks" if not po.supplier_id else f"#{po.supplier_id}"),
            "qty": sum(float(p.qty) for p in pls),
            "received": sum(float(p.received_qty or 0) for p in pls),
        })
    shorts = procurement.short_lines(db, order)
    from ..models import Prescription
    rx = db.get(Prescription, order.prescription_id) if order.prescription_id else None
    lab_job = order_svc.order_lab_job(db, order.id)
    from ..models import Patient, Staff
    patient = db.get(Patient, order.patient_id) if order.patient_id else None
    from ..services import stock_requests as req_svc
    from ..services.barcodes import lens_codes_of
    lens = lens_codes_of(db, order_id=order.id)
    specials = _specials(db, order, lines)
    return render(request, "order_view.html",
                  {"special_summary": special_orders.summary, "user": user, "order": order, "lines": lines, "cust": cust,
                   "specials": specials, "specials_todo": [s for s in specials if s["missing"]],
                   "brand_names": _brand_names(db) if specials else [],
                   "details_open": bool(request.query_params.get("details")),
                   "lens": lens, "lens_active": any(c.status == "active" for cs in lens.values() for c in cs),
                   "shop": db.get(Shop, order.shop_id),
                   "deliveries": deliveries, "quote": quote,
                   "just_paid": just_paid, "paid_now": round(sum(a.amount for a in _taken_together(db, just_paid)), 2) if just_paid else 0,
                   "money": money, "payments": payments, "in_shop": in_shop,
                   "pay_methods": order_svc.COLLECT_METHODS,
                   "po_links": po_links, "shorts": shorts,
                   "promised": procurement.promised_date(db, order),
                   "can_procure": _auth.has_perm(user, "purchasing"),
                   "rx": rx, "rx_text": order_svc.rx_summary(rx),
                   "patient": patient,
                   "seller": _seller_name(db, order),
                   "consultant": db.get(Staff, order.consultant_id) if order.consultant_id else None,
                   "hold": discounts.hold_reason(order),
                   "hold_pct": discounts.order_pct(db, order) if order.disc_state else 0,
                   "patient_age": cust_svc.age_years(patient.birth_date) if patient else None,
                   "requests": req_svc.for_order(db, order.id),
                   "edit_block": order_svc.edit_block(db, order),
                   "split_block": order_svc.split_block(db, order),
                   **_flow_context(db, order, lab_job),
                   "fixed_lines": order_svc.fixed_lines(db, order),
                   "split_from": _split_from(db, order),
                   "split_into": db.execute(select(SalesOrder).where(
                       SalesOrder.note == f"Split from {order.number}").order_by(SalesOrder.id)).scalars().all(),
                   "notices": [n for n in notices_svc.unread(db, [order.shop_id], 50)
                               if n.link == f"/orders/{order.id}"],
                   "req_labels": req_svc.STATUS_LABEL,
                   "stock_needs": bool(order.status in ("open", "partial")
                                       and req_svc.order_needs(db, order)),
                   "lab_job": lab_job, "lab_stages": order_svc.LAB_STAGES,
                   "lab_overdue": bool(lab_job and lab_job.promised_on
                                       and lab_job.status not in ("ready", "delivered", "cancelled")
                                       and lab_job.promised_on.date() < datetime.now().date()),
                   "page_title": order.number})


# ------------------------------------------------- prescription + lab job
def _typed_details(form) -> dict:
    """Date of birth and gender sent with a customer typed on the order."""
    from ..web import parse_date
    raw = str(form.get("customer_birth_date") or "").strip()
    try:
        born = parse_date(raw) if raw else None
    except ValueError:
        raise ValueError("enter the date of birth as dd/mm/yyyy")
    return {"birth_date": born, "gender": str(form.get("customer_gender") or "")}


@router.get("/api/customers/{cid}/prescriptions")
def customer_prescriptions(cid: int, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    """The customer's prescriptions, newest first, for the order form."""
    from ..models import Prescription
    rows = db.execute(select(Prescription).where(Prescription.customer_id == cid)
                      .order_by(Prescription.id.desc()).limit(20)).scalars().all()
    return [{"id": r.id, "number": r.number, "patient_id": r.patient_id or 0,
             "date": (r.issued_on or r.created_at).strftime("%d/%m/%Y") if (r.issued_on or r.created_at) else "",
             "by": r.optometrist or "", "summary": order_svc.rx_summary(r),
             "od": {"sph": r.right_sphere, "cyl": r.right_cylinder, "axis": r.right_axis, "add": r.right_add},
             "os": {"sph": r.left_sphere, "cyl": r.left_cylinder, "axis": r.left_axis, "add": r.left_add},
             "pd": r.pd}
            for r in rows]


@router.post("/orders/{order_id}/lab-job")
async def order_make_lab_job(order_id: int, request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    if order.status not in ("open", "partial"):
        raise HTTPException(409, f"order is {order.status}")
    try:
        order_svc.make_lab_job(db, order, str(form.get("lab_name") or "in-store"))
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/{order_id}/lab-status")
async def order_lab_status(order_id: int, request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    _order_to_change(db, user, order_id)
    form = await request.form()
    job = order_svc.order_lab_job(db, order_id)
    if not job:
        raise HTTPException(404, "this order has no lab job")
    try:
        order_svc.set_lab_status(db, job, str(form.get("status") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


# ------------------------------------------------- back-to-back procurement
@router.get("/orders/{order_id}/procure")
def procure_form(order_id: int, request: Request,
                 user=Depends(auth.require_perm("purchasing")),
                 db: Session = Depends(get_main_session)):
    """Wizard: pick supplier + qty for each sales-order line that needs
    buying; one PO per supplier is created on submit."""
    from ..services import procurement
    order = _order_to_change(db, user, order_id)
    shorts = procurement.short_lines(db, order)
    rows = []
    for s in shorts:
        cands = procurement.supplier_candidates(db, s["product_id"])
        rows.append({
            **s,
            "suppliers": cands,
            "last_cost": procurement.last_cost(db, s["product_id"]),
            "product": db.get(Product, s["product_id"]),
        })
    if not rows:
        return redirect(f"/orders/{order_id}")
    return render(request, "procure.html", {
        "user": user, "order": order, "rows": rows,
        "page_title": f"Create Purchases — {order.number}",
    })


@router.post("/orders/{order_id}/procure")
async def procure_submit(order_id: int, request: Request,
                         user=Depends(auth.require_perm("purchasing")),
                         db: Session = Depends(get_main_session)):
    from ..services import procurement
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    selections = []
    for so_line_id in form.getlist("so_line_id"):
        try:
            qty = float(form.get(f"qty_{so_line_id}", 0) or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty <= 0:
            continue
        supplier = form.get(f"supplier_{so_line_id}", "")
        if not supplier:
            raise HTTPException(400, "pick a supplier for every line you buy")
        cost = form.get(f"cost_{so_line_id}", "")
        expected_raw = form.get(f"expected_{so_line_id}", "")
        selections.append({
            "so_line_id": int(so_line_id),
            "supplier_id": int(supplier),
            "qty": qty,
            "unit_cost": float(cost) if cost else 0.0,
            "expected": parse_date(expected_raw)
            if expected_raw else None,
        })
    if not selections:
        raise HTTPException(400, "nothing to buy — enter a quantity on at least one line")
    for po in procurement.create_purchases_for_order(db, order=order, user_id=user.id,
                                                     selections=selections):
        notices_svc.po_sent(db, po, None, user.id)
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/convert/{qid}")
def order_convert(qid: int, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    """Convert a quotation into a Sales Order (no stock/ledger impact)."""
    from ..models import Quotation, QuotationLine
    q = db.get(Quotation, qid)
    if not q or q.sale_id or q.order_id:
        raise HTTPException(404, "quotation not found or already converted")
    require_shop(user, q.shop_id)
    qlines = db.execute(select(QuotationLine).where(
        QuotationLine.quotation_id == q.id)).scalars().all()
    lines = [{"product_id": ql.product_id, "description": ql.description,
              "qty": ql.qty, "unit_price": ql.price, "discount": ql.discount,
              "tax_rate": ql.tax_rate, "incl_tax": bool(ql.incl_tax),
              "rx_eye": ql.rx_eye, "rx_sph": ql.rx_sph, "rx_cyl": ql.rx_cyl,
              "rx_axis": ql.rx_axis, "rx_add": ql.rx_add}
             for ql in qlines if ql.qty > 0]
    try:
        order = order_svc.create_sales_order(
            db, shop_id=q.shop_id, customer_id=q.customer_id, lines=lines,
            user_id=user.id, quotation_id=q.id, discount=q.discount,
            note=q.note, seller_id=q.seller_id, user=user,
            billed_by=user.full_name or user.username)
    except ValueError as e:
        raise HTTPException(409, str(e))
    q.order_id = order.id
    db.commit()
    return redirect(f"/orders/{order.id}")


@router.post("/orders/{order_id}/collect")
async def order_collect(order_id: int, request: Request,
                        user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    """Take a first payment, or the rest, on this sales order.

    Unpaid invoices of the order are settled first; anything beyond them is
    booked as a customer advance and used when the order is delivered.
    """
    form = await request.form()
    order = _order_to_change(db, user, order_id)
    try:
        adv = order_svc.collect_on_order(
            db, order, amount=float(form.get("amount", 0) or 0),
            method=str(form.get("method") or "cash"),
            note=str(form.get("note", "") or "").strip(), user_id=user.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}" + (f"?receipt={adv.id}" if adv else ""))


@router.post("/orders/{order_id}/deliver")
async def order_deliver(order_id: int, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    _order_to_change(db, user, order_id)
    form = await request.form()
    qtys = {}
    for key, val in form.items():
        if key.startswith("deliver_"):
            try:
                q = float(val or 0)
            except ValueError:
                continue
            if q > 0:
                qtys[int(key.split("_", 1)[1])] = q
    try:
        order_svc.deliver_order(db, order_id, qtys, user_id=user.id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/{order_id}/parcel")
async def order_parcel(order_id: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    """The shop opens the parcel from head office: intact, or damaged on the way."""
    from ..services import quality
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    try:
        quality.receive_parcel(db, order, intact=form.get("result") != "damaged",
                               reason=form.get("reason", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/{order_id}/return-parcel")
async def order_return_parcel(order_id: int, request: Request, user=Depends(auth.require_user),
                              db: Session = Depends(get_main_session)):
    """The shop hands the damaged glasses to a courier, back to head office."""
    from ..services import supply
    order = _order_to_change(db, user, order_id)
    sh = supply.return_pending(db, order.id)
    if sh is None:
        raise HTTPException(409, "Nothing is waiting to go back to head office for this order.")
    form = await request.form()
    try:
        supply.hand_to_courier(db, sh, str(form.get("courier") or ""), str(form.get("courier_ref") or ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/{order_id}/send-for-fitting")
def order_send_for_fitting(order_id: int, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    """The frame held for the order goes to the head office lab."""
    from ..services import stock_requests as req_svc
    order = _order_to_change(db, user, order_id)
    try:
        req_svc.send_for_fitting(db, order, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.get("/orders/{order_id}/tag")
@router.get("/head-office/orders/{order_id}/tag")
def order_tag(order_id: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """The dispatch tag for the parcel: order number as a barcode, the shop,
    the customer and what is inside. The shop scans it to find the order."""
    from fastapi.responses import HTMLResponse
    from html import escape
    from ..services import labels
    from ..services.stock_requests import is_head_office_user
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    if not is_head_office_user(user):
        require_shop(user, order.shop_id)
    shop = db.get(Shop, order.shop_id)
    cust = db.get(Customer, order.customer_id) if order.customer_id else None
    job = order_svc.order_lab_job(db, order.id)
    bars = labels.svg(labels.code128_modules(order.number), 60, 14)
    rows = "".join(f"<li>{escape(l.description)}</li>" for l in db.execute(
        select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars())
    if order.is_customer_own_frame:
        rows += f"<li>Customer's own frame: {escape(order.cof_details or '')}</li>"
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Tag {escape(order.number)}</title>
<style>body{{font:13px system-ui,sans-serif;margin:0}}.tag{{width:90mm;border:1px dashed #999;padding:5mm;margin:6mm}}
h1{{font-size:20px;margin:0 0 2mm}}.to{{font-size:15px;font-weight:700}}ul{{margin:2mm 0 0 4mm;padding:0}}
@media print{{.tag{{border:0;margin:0}}button{{display:none}}}}</style></head><body>
<div class="tag"><div class="to">To: {escape(shop.name if shop else '')}</div>
<h1>{escape(order.number)}</h1>{bars}
<div>{escape(cust.name if cust else '')} {escape(cust.phone if cust and cust.phone else '')}</div>
{f'<div>Lab job {escape(job.number)}</div>' if job else ''}<ul>{rows}</ul></div>
<button onclick="print()">Print</button></body></html>"""
    return HTMLResponse(page)


@router.post("/orders/{order_id}/split")
async def order_split(order_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Move some lines, or part of a line, to a new order for the same customer."""
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    moves = {}
    for key, val in form.items():
        if key.startswith("move_") and key[5:].isdigit():
            try:
                moves[int(key[5:])] = float(val or 0)
            except ValueError:
                raise HTTPException(400, "enter the quantities as numbers")
    try:
        new = order_svc.split_order(db, order, moves, user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{new.id}")


@router.post("/orders/{order_id}/cancel")
async def order_cancel(order_id: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    """Cancelled at once, or (once head office or the lab has started) sent to
    head office to approve."""
    from ..services import aftercare
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    try:
        aftercare.ask_cancel(db, order, form.get("reason", ""), user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}")


@router.post("/orders/{order_id}/aftercare/{action}")
async def order_aftercare(order_id: int, action: str, request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    """Free adjustment, or a free recheck with the doctor."""
    from ..services import aftercare
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    try:
        if action == "alignment":
            aftercare.alignment(db, order, str(form.get("note") or "").strip()[:150], user.id)
        elif action == "recheck":
            aftercare.recheck(db, order, " ".join(str(form.get("complaint") or "").split())[:150], user.id)
        else:
            raise HTTPException(404)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{order_id}#aftercare")


@router.post("/orders/{order_id}/remake")
async def order_remake(order_id: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    """A free remake order: the doctor's new power, or a warranty defect."""
    from ..services import aftercare
    order = _order_to_change(db, user, order_id)
    form = await request.form()
    try:
        new = aftercare.remake_order(db, order, str(form.get("kind") or ""), form.get("reason", ""), user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/orders/{new.id}")


# ------------------------------------------------------------------ advances

@router.get("/advances/{adv_id}/receipt")
def advance_receipt(adv_id: int, request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session), next: str = ""):
    """Receipt for money taken before the final bill. It shows the order as it
    stood when this money was taken, so a reprint reads the same.
    next=new prints it at once and goes on to a new sales order."""
    from ..models import Patient
    from ..services.india import words_inr
    adv = db.get(CustomerAdvance, adv_id)
    if not adv:
        raise HTTPException(404)
    order = db.get(SalesOrder, adv.order_id) if adv.order_id else None
    shop = db.get(Shop, adv.shop_id)
    before, items = 0.0, []
    parts = _taken_together(db, adv)
    adv, amount = parts[0], round(sum(a.amount for a in parts), 2)
    if order:
        from ..services.tax_categories import Lookup
        look = Lookup(db)
        before = sum(a.amount - a.refunded for a in db.execute(select(CustomerAdvance).where(
            CustomerAdvance.order_id == order.id, CustomerAdvance.id < adv.id)).scalars())
        before += sum(p.amount for p in db.execute(select(Payment).join(Sale, Sale.id == Payment.sale_id).where(
            Sale.order_id == order.id, Sale.ref_sale_id.is_(None), Payment.method != "credit",
            Payment.created_at < adv.created_at)).scalars())
        items = [{"name": l.description or (p.name if p else ""), "qty": l.qty, "gst": round((l.tax_rate or 0) * 100, 2),
                  "hsn": l.hsn_code or look.hsn(p)} for l, p in db.execute(
            select(SalesOrderLine, Product).outerjoin(Product, Product.id == SalesOrderLine.product_id)
            .where(SalesOrderLine.order_id == order.id).order_by(SalesOrderLine.id))]
    return render(request, "advance_receipt.html", {
        "user": user, "adv": adv, "order": order, "shop": shop, "items": items,
        "parts": parts, "amount": amount, "refunded": round(sum(a.refunded for a in parts), 2), "go_new": next == "new",
        "customer": db.get(Customer, adv.customer_id),
        "patient": db.get(Patient, order.patient_id) if order and order.patient_id else None,
        "number": f"ADV-{shop.code if shop else adv.shop_id}-{adv.id:05d}",
        "before": round(before, 2),
        "balance": round(max(order.total - before - amount, 0.0), 2) if order else 0.0,
        "words": words_inr(amount), "page_title": "Advance receipt"})


@router.post("/advances/add")
async def advance_add_v2(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    """Accounted advance collection (JE: cash/bank vs customer deposits)."""
    form = await request.form()
    order = _order_to_change(db, user, int(form["order_id"])) if form.get("order_id") else None
    shop_id = order.shop_id if order else posted_shop_id(request, db, user, form.get("shop_id"))
    try:
        if order:      # same rules as collecting on the order's own page
            adv = order_svc.collect_on_order(
                db, order, amount=float(form.get("amount", 0) or 0),
                method=str(form.get("method") or "cash"),
                note=str(form.get("note", "") or ""), user_id=user.id)
        else:
            adv = order_svc.add_advance(
                db, shop_id=shop_id,
                customer_id=int(form.get("customer_id", 0) or 0),
                amount=float(form.get("amount", 0) or 0),
                method=form.get("method", "cash"),
                note=form.get("note", ""), user_id=user.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    back = form.get("back") or ("/advances" + (f"?saved={adv.id}" if adv else ""))
    return redirect(back)


@router.post("/advances/{adv_id}/refund")
async def advance_refund(adv_id: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    adv = db.get(CustomerAdvance, adv_id)
    if not adv:
        raise HTTPException(404)
    require_shop(user, adv.shop_id)
    form = await request.form()
    try:
        order_svc.refund_advance(db, adv_id, user_id=user.id,
                                 method=str(form.get("method") or "cash"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return redirect(f"/orders/{adv.order_id}" if form.get("from_order") and adv.order_id else "/advances")
