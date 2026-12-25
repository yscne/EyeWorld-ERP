"""Sales Order lifecycle: order -> (advance) -> delivery/invoicing -> close.

An order never touches stock or the ledger by itself. Delivery converts the
delivered quantities into a normal Sale (which books revenue, COGS, stock and
AR), and any customer advance balance is then applied against the invoice's
receivable.
"""
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (AdvanceAllocation, Customer, CustomerAdvance, LabJob, POLine,
                      Prescription, Product, Quotation, QuotationLine, Receivable, Sale,
                      SaleLine, SalesOrder, SalesOrderLine)
from . import accounting, discounts, pricing, reservations, special_orders, visits
from .sync_capture import capture, txn
from .workflow import set_stage
from .tax_categories import Lookup
from .common import eye_label
from .finance import next_number
from .numbering import next_in_series, shop_prefix


def _fnum(v):
    """Optional float from JSON line input ('' / None -> None)."""
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# how money is taken from a customer: (stored value, ledger account)
PAY_ACC = {"cash": "1100", "card": "1110", "wallet": "1110", "upi": "1110",
           "transfer": "1110", "bank": "1120"}
COLLECT_METHODS = ("cash", "card", "wallet", "bank")


def sale_due(session: Session, sale: Sale) -> float:
    """What the customer still owes on an invoice, after payments and advances."""
    from ..models import Payment
    if sale.ref_sale_id or sale.status == "refunded":
        return 0.0
    rec = session.execute(select(Receivable).where(
        Receivable.sale_id == sale.id).limit(1)).scalar_one_or_none()
    if rec:
        return 0.0 if rec.status == "paid" else round(max(rec.amount - rec.paid, 0.0), 2)
    paid = sum(p.amount for p in session.execute(select(Payment).where(
        Payment.sale_id == sale.id, Payment.method != "credit")).scalars())
    return round(max(sale.total - paid, 0.0), 2)


def _free(adv: CustomerAdvance) -> float:
    return round(adv.amount - adv.applied - adv.refunded, 2)


def _usable_advances(session: Session, customer_id: int,
                     order_id: int | None) -> list[CustomerAdvance]:
    """Unspent advances an order may use: its own first, then the customer's
    others, oldest first. Money taken on another order that is still open is
    kept for that order."""
    rows = session.execute(
        select(CustomerAdvance).where(CustomerAdvance.customer_id == customer_id)
        .order_by(CustomerAdvance.created_at, CustomerAdvance.id)).scalars().all()
    others = {a.order_id for a in rows if a.order_id and a.order_id != order_id}
    held = set(session.execute(select(SalesOrder.id).where(
        SalesOrder.id.in_(others), SalesOrder.status.in_(("open", "partial")))).scalars()) if others else set()
    rows = [a for a in rows if _free(a) > 0.009 and a.order_id not in held]
    return sorted(rows, key=lambda a: not (order_id and a.order_id == order_id))


def order_money(session: Session, order: SalesOrder) -> dict:
    """Where an order stands: what is paid, what is still due, what is held.

    owed   - unpaid part of invoices already raised
    held   - money taken on this order that no invoice has used yet
    due    - everything the customer still has to pay for this order
    credit - the customer's other unspent advances, used when it is delivered
    ask    - what to collect now: the due less that credit
    """
    sales = session.execute(select(Sale).where(
        Sale.order_id == order.id, Sale.ref_sale_id.is_(None),
        Sale.status != "refunded").order_by(Sale.id)).scalars().all()
    dues = {s.id: sale_due(session, s) for s in sales}
    owed = round(sum(dues.values()), 2)
    to_invoice = (round(max(order.total - (order.amount_paid or 0.0), 0.0), 2)
                  if order.status in ("open", "partial") else 0.0)
    held = round(sum(_free(a) for a in session.execute(select(CustomerAdvance).where(
        CustomerAdvance.order_id == order.id)).scalars()), 2)
    credit = 0.0
    if order.customer_id and order.status != "cancelled":
        credit = round(sum(_free(a) for a in _usable_advances(session, order.customer_id, order.id)
                           if a.order_id != order.id), 2)
    to_come = max(to_invoice - held, 0.0)
    due = round(owed + to_come, 2)
    return {"owed": owed, "to_invoice": to_invoice, "held": held, "due": due,
            "paid": round(sum(s.total - dues[s.id] for s in sales) + held, 2),
            "credit": credit, "ask": round(due - min(credit, to_come), 2), "dues": dues}


def collect_on_order(session: Session, order: SalesOrder, *, amount: float,
                     method: str = "cash", note: str = "",
                     user_id: int | None = None) -> CustomerAdvance | None:
    """Take money on a sales order. It pays invoices already raised first; the
    rest is kept as an advance until the goods are delivered. Returns that
    advance, or None when invoices took it all."""
    if order.status == "cancelled":
        raise ValueError("this order is cancelled — no payment can be taken on it")
    if method not in COLLECT_METHODS and method != "upi":
        raise ValueError("choose how the customer paid")
    amount = round(float(amount), 2)
    if not amount > 0:
        raise ValueError("enter an amount greater than zero")
    money = order_money(session, order)
    if money["due"] <= 0.009:
        raise ValueError("this order is already fully paid")
    if amount > money["due"] + 0.009:
        raise ValueError(f"only {money['due']:.2f} is still due on this order")
    if amount > money["owed"] + 0.009 and not order.customer_id:
        raise ValueError("order has no customer — cannot take an advance")
    left, adv = amount, None
    with txn():
        for sale_id, owed in money["dues"].items():
            part = round(min(left, owed), 2)
            if part > 0.009:
                settle_receivable(session, sale_id=sale_id, amount=part,
                                  method=method, reference=note, user_id=user_id)
                left = round(left - part, 2)
        if left > 0.009:
            adv = add_advance(session, shop_id=order.shop_id, customer_id=order.customer_id,
                              amount=left, method=method,
                              note=note or f"Part payment on {order.number}",
                              user_id=user_id, order_id=order.id)
    return adv


LAB_STAGES = ["ordered", "surfaced", "edged", "fitted", "ready", "delivered"]


def _rx_num(v, sign: bool = True) -> str:
    if v is None:
        return ""
    return f"{v:+.2f}" if sign else f"{v:g}"


def rx_summary(rx) -> str:
    """One-line Rx for the lab ticket, e.g. 'RE -2.00 / -0.50 x 175  LE -1.75  ADD +1.00  PD 63'."""
    if rx is None:
        return ""
    def eye(tag, sph, cyl, axis):
        if sph is None and cyl is None:
            return ""
        out = f"{tag} {_rx_num(sph) or 'PL'}"
        if cyl:
            out += f" / {_rx_num(cyl)}" + (f" x {int(axis)}" if axis is not None else "")
        return out
    parts = [eye("RE", rx.right_sphere, rx.right_cylinder, rx.right_axis),
             eye("LE", rx.left_sphere, rx.left_cylinder, rx.left_axis)]
    add = rx.right_add if rx.right_add is not None else rx.left_add
    if add:
        parts.append(f"ADD {_rx_num(add)}")
    if rx.pd:
        parts.append(f"PD {_rx_num(rx.pd, sign=False)}")
    return "  ".join(p for p in parts if p)[:160]


def _lines_rx_summary(session: Session, order: SalesOrder) -> str:
    """Rx typed on the order's lens lines, when no prescription is attached."""
    bits = []
    for ln in session.execute(select(SalesOrderLine).where(
            SalesOrderLine.order_id == order.id).order_by(SalesOrderLine.id)).scalars():
        if ln.rx_sph is None and ln.rx_cyl is None:
            continue
        tag = eye_label(ln.rx_eye) or "?"
        b = f"{tag} {_rx_num(ln.rx_sph) or 'PL'}"
        if ln.rx_cyl:
            b += f" / {_rx_num(ln.rx_cyl)}" + (f" x {int(ln.rx_axis)}" if ln.rx_axis is not None else "")
        if ln.rx_add:
            b += f" ADD {_rx_num(ln.rx_add)}"
        bits.append(b)
    return "  ".join(bits)[:160]


def order_lab_job(session: Session, order_id: int) -> LabJob | None:
    return session.execute(select(LabJob).where(LabJob.order_id == order_id)
                           .order_by(LabJob.id.desc()).limit(1)).scalars().first()


def make_lab_job(session: Session, order: SalesOrder, lab_name: str = "in-store",
                 t=None) -> LabJob:
    """Lab job for an order: the customer, its Rx and the promised date go to the lab."""
    if not order.customer_id:
        raise ValueError("a lab job needs a customer on the order")
    if order.status == "cancelled":
        raise ValueError("order is cancelled")
    if discounts.hold_reason(order):
        raise ValueError(f"the order cannot go to the lab: {discounts.hold_reason(order)}")
    existing = order_lab_job(session, order.id)
    if existing and existing.status != "cancelled":
        return existing
    rx = session.get(Prescription, order.prescription_id) if order.prescription_id else None
    job = LabJob(
        number=next_number(session, LabJob, "JOB"), order_id=order.id,
        customer_id=order.customer_id, shop_id=order.shop_id,
        prescription_id=order.prescription_id,
        rx_summary=rx_summary(rx) or _lines_rx_summary(session, order),
        lab_name=(lab_name or "in-store").strip()[:80] or "in-store",
        promised_on=order.expected_date, status="ordered",
        notes=(f"For {order.number}" + (f" · Customer's own frame: {order.cof_details or 'yes'}"
                                        if order.is_customer_own_frame else ""))[:200],
    )
    session.add(job)
    session.flush()
    if t is not None:
        capture(session, job, "insert", t)
    else:
        with txn() as t2:
            capture(session, job, "insert", t2)
    return job


def set_lab_status(session: Session, job: LabJob, status: str) -> LabJob:
    """A head office lab's glasses become ready only through their final check
    and the shop receiving the parcel."""
    if status not in LAB_STAGES + ["cancelled"]:
        raise ValueError(f"unknown lab status {status!r}")
    if status == "ready" and job.lab_shop_id and job.status != "ready":
        from .quality import outward_state
        if job.status != "fitted" or outward_state(session, job) != "passed":
            raise ValueError("glasses made at head office pass their final check there, then the shop "
                             "receives the parcel; that makes them ready")
    job.status = status
    order = session.get(SalesOrder, job.order_id) if job.order_id else None
    if status == "fitted":
        set_stage(session, order, "outward_qc")
    elif status in ("surfaced", "edged", "ordered") and order is not None and job.lab_shop_id:
        set_stage(session, order, "sent_to_lab", back=order.workflow_stage == "outward_qc")
    elif status == "ready" and not job.lab_shop_id:
        set_stage(session, order, "ready_for_pickup")
    if status == "ready" and not job.ready_at:
        job.ready_at = datetime.utcnow()
    if status == "delivered" and not job.delivered_at:
        job.delivered_at = datetime.utcnow()
    with txn() as t:
        capture(session, job, "update", t)
    return job


def next_order_number(session: Session, shop_id: int | None) -> str:
    """The shop's next order ID, e.g. MAL-00012: it starts with the shop and
    each shop counts on its own (also shown on the empty form)."""
    return next_in_series(session, SalesOrder.number, shop_prefix(session, shop_id) + "-")


def _line_code(p: Product | None) -> str:
    """The barcode a line shows: the item's own code. A custom lens gets its
    lens code once the order is saved (barcodes.lens_codes_for_request_line)."""
    from .barcodes import code_for, is_one_off
    if p is None or is_one_off(p):
        return ""
    return code_for(None, p)[:40]


def _add_lines(session: Session, order: SalesOrder, lines: list[dict], *, previous=None,
               agreed: dict[int, set] | None = None) -> None:
    """Write the order's lines and totals. agreed: given when a person typed the
    lines; a product then keeps its own price, or one agreed before (by product). Every discount comes off before GST:
    the line's own discount (percent or amount) plus its share of the order
    discount, so the order discount lowers the tax too."""
    rows = []
    look = Lookup(session)
    for ln in lines:
        if not isinstance(ln, dict):
            raise ValueError("Invalid order line")
        pid = ln.get("product_id")
        qty = special_orders.number(ln.get("qty"), "quantity")
        if qty <= 0:
            raise ValueError("Enter a positive quantity")
        p = session.get(Product, pid) if pid else None
        if pid and not p:
            raise ValueError("Product not found")
        if agreed is not None and p is not None and not order.remake_type:
            ln = dict(ln, unit_price=discounts.fixed_rate(p, ln.get("unit_price"), agreed.get(p.id, ())))
        if ln.get("special") is not None:
            ln, p = special_orders.prepare(session, look, ln, p, order.remake_type, previous)
            pid = p.id
        elif not p:
            raise ValueError("Choose a product or enter special order details")
        # a remake costs the customer nothing
        price = 0.0 if order.remake_type else float(ln.get("unit_price", 0) or 0) or (p.price if p else 0.0)
        # tax rate stored as a fraction (0.18 = 18%), same as Sale lines;
        # an explicit 0 means zero-rated, omit it to use the product's rate
        raw_rate = ln.get("tax_rate")
        rate = (float(raw_rate) if raw_rate not in (None, "")
                else (p.tax_rate if p else 0.0))
        if not 0 <= rate <= 1:
            raise ValueError("Enter the GST as a percentage between 0 and 100")
        pct = _fnum(ln.get("disc_pct")) or 0.0
        disc = pricing.line_discount(qty, price, pct, ln.get("discount"))
        if p and not look.has_power(p):
            # frames, cases and the like have no eye side or power
            ln = {k: v for k, v in ln.items() if not k.startswith("rx_")}
        # the rate is the MRP, GST included; lines agreed before that keep GST on top
        incl = bool(ln.get("incl_tax", True))
        rows.append((ln, p, pid, qty, price, rate, pct, disc, incl))
    shares = pricing.spread_bill_discount(
        [r[3] * r[4] - r[7] for r in rows], order.discount or 0.0)
    subtotal = tax_total = 0.0
    for (ln, p, pid, qty, price, rate, pct, disc, incl), share in zip(rows, shares):
        amt = pricing.amounts(qty, price, disc + share, rate, incl)
        session.add(SalesOrderLine(
            order_id=order.id, product_id=pid,
            description=ln.get("description", "") or (p.name if p else ""),
            qty=qty, delivered_qty=0, unit_price=price, discount=amt["disc"],
            disc_pct=round(pct, 2) if pct > 0 and not share else 0.0,
            tax_rate=rate, incl_tax=incl, line_total=amt["total"],
            brand=(ln.get("brand", "") or (p.brand.name if p and p.brand else ""))[:60],
            model=(ln.get("model", "") or (p.model if p else ""))[:60],
            colour=(ln.get("colour", "") or (p.colour if p else ""))[:40],
            size=(ln.get("size", "") or (p.size if p else ""))[:20],
            barcode=_line_code(p),
            hsn_code=(ln.get("hsn_code", "") or look.hsn(p))[:12],
            rx_eye=str(ln.get("rx_eye", "") or "")[:4],
            rx_sph=_fnum(ln.get("rx_sph")),
            rx_cyl=_fnum(ln.get("rx_cyl")),
            rx_axis=_fnum(ln.get("rx_axis")),
            rx_add=_fnum(ln.get("rx_add")),
            rx_pd=str(ln.get("rx_pd", "") or "")[:12],
            special_details=ln["special_details"] if ln.get("special") is not None else "",
            force_order=bool(ln.get("force_order")),
        ))
        subtotal += amt["net"]
        tax_total += amt["tax"]
    if subtotal <= 0 and not order.remake_type:
        raise ValueError("order has no value")
    # subtotal is the taxable value; order.discount (already in the lines)
    # is kept only to show how much came off the whole order
    order.discount = round(sum(shares), 2)
    order.subtotal = round(subtotal, 2)
    order.tax = round(tax_total, 2)
    order.total = round(subtotal + tax_total, 2)


def disc_in_lines(order: SalesOrder) -> bool:
    """Orders saved before discounts came off pre-GST took the order discount
    off the total only; newer ones carry it inside the line discounts."""
    return abs(round((order.subtotal or 0) + (order.tax or 0) - (order.total or 0), 2)) < 0.05


def _name(raw) -> str:
    return " ".join(str(raw or "").split())[:80]


def create_sales_order(
    session: Session, *, shop_id: int, customer_id: int | None,
    lines: list[dict], user_id: int | None = None,
    quotation_id: int | None = None, expected_date=None,
    discount: float = 0.0, note: str = "",
    prescription_id: int | None = None, lab_name: str | None = None,
    order_date: datetime | None = None, patient_id: int | None = None,
    seller_id: int | None = None, consultant_id: int | None = None, user=None,
    own_frame: bool = False, own_frame_details: str = "",
    remake_of: SalesOrder | None = None, remake_type: str = "", remake_reason: str = "",
    seller_name: str = "", billed_by: str = "", remarks: str = "",
) -> SalesOrder:
    """user: when given, their discount limit applies; an order above it is
    saved but held until the discount is approved.
    lab_name: when given, a lab job is made for the order (needs a customer).
    own_frame: the customer brought their own frame for the lenses; it is no
    stock of ours, only described (own_frame_details)."""
    if not lines:
        raise ValueError("no lines")
    if prescription_id:
        rx = session.get(Prescription, prescription_id)
        if not rx or not customer_id or rx.customer_id != customer_id:
            raise ValueError("that prescription belongs to a different customer")
    if lab_name is not None and not customer_id:
        raise ValueError("a lab job needs a customer — enter the customer's name or phone")
    when = datetime.utcnow()
    if order_date and order_date.date() > datetime.now().date():
        raise ValueError("the order date cannot be in the future")
    with txn() as t:
        order = SalesOrder(
            number=next_order_number(session, shop_id), patient_id=patient_id,
            shop_id=shop_id, customer_id=customer_id, quotation_id=quotation_id,
            prescription_id=prescription_id or None, expected_date=expected_date, discount=round(discount, 2),
            seller_id=seller_id, consultant_id=consultant_id,
            note=note, created_by=user_id, created_at=when, order_date=order_date or when,
            status="open", workflow_stage="draft",
            is_customer_own_frame=bool(own_frame),
            cof_details=str(own_frame_details or "").strip()[:300] if own_frame else "",
            parent_order_id=remake_of.id if remake_of is not None else None,
            remake_type=remake_type if remake_of is not None else "",
            remake_reason=str(remake_reason or "").strip()[:300] if remake_of is not None else "",
            seller_name=_name(seller_name), billed_by=_name(billed_by), remarks=str(remarks or "").strip()[:500],
        )
        session.add(order)
        session.flush()
        agreed: dict[int, set] = {}
        if quotation_id:        # what was quoted holds
            for pid, price in session.execute(select(QuotationLine.product_id, QuotationLine.price).where(
                    QuotationLine.quotation_id == quotation_id, QuotationLine.product_id.is_not(None))):
                agreed.setdefault(pid, set()).add(price)
        _add_lines(session, order, lines, agreed=agreed if user is not None else None)
        reservations.sync_shop(session, order, t)
        if quotation_id:
            q = session.get(Quotation, quotation_id)
            if q:
                q.status = "won"
        capture(session, order, "insert", t)
        held = discounts.judge_order(session, order, user) if user is not None else False
        if lab_name is not None:
            if held:
                order.lab_wait = (lab_name or "in-store")[:80]
                capture(session, order, "update", t)
            else:
                make_lab_job(session, order, lab_name, t)
        visits.order_made(session, order, t)
    return order


def edit_block(session: Session, order: SalesOrder) -> str:
    """Why a saved order can no longer be edited, or '' when it can: only
    until something is delivered or head office has acted on its back orders."""
    if order.status not in ("open",):
        return f"the order is {order.status}"
    if (order.note or "").startswith(POS_NOTE):
        return "a till sale cannot be edited here"
    if any((l.delivered_qty or 0) > 0 for l in session.execute(select(SalesOrderLine).where(
            SalesOrderLine.order_id == order.id)).scalars()):
        return "part of the order is delivered"
    from .stock_requests import for_order
    if any(r.status in ("sent", "ordered", "received") for r in for_order(session, order.id)):
        return "head office has already sent or ordered stock for it"
    from .procurement import linked_pos
    if any(po.status not in ("draft", "cancelled") for po in linked_pos(session, order)):
        return "a purchase order has already been sent for it"
    return ""


def update_sales_order(
    session: Session, order: SalesOrder, *, lines: list[dict], user_id: int | None = None,
    customer_id: int | None = None, expected_date=None, order_date: datetime | None = None,
    prescription_id: int | None = None, patient_id: int | None = None, note: str | None = None,
    seller_id: int | None = None, consultant_id: int | None = None, user=None,
    own_frame: bool | None = None, own_frame_details: str = "",
    seller_name: str | None = None, billed_by: str | None = None, remarks: str | None = None,
) -> SalesOrder:
    """Replace a saved order's lines and header. Its waiting back-order request
    and draft PO are withdrawn; the caller raises fresh ones for the new lines."""
    why = edit_block(session, order)
    if why:
        raise ValueError(f"this order cannot be edited: {why}")
    if not lines:
        raise ValueError("no lines")
    if prescription_id:
        rx = session.get(Prescription, prescription_id)
        if not rx or not customer_id or rx.customer_id != customer_id:
            raise ValueError("that prescription belongs to a different customer")
    if order_date and order_date.date() > datetime.now().date():
        raise ValueError("the order date cannot be in the future")
    if customer_id != order.customer_id and order_money(session, order)["held"] > 0.009:
        # the advance belongs to the customer who paid it
        raise ValueError("an advance is held on this order — refund it before changing the customer")
    from .stock_requests import OPEN, _drop_draft, for_order
    before, was = discounts.deal(session, order), order.disc_state or ""
    with txn() as t:
        for req in for_order(session, order.id):
            if req.status in OPEN:
                _drop_draft(session, req, t)
                req.status, req.reply = "cancelled", "Sales order edited"
                req.handled_by, req.handled_at = user_id, datetime.utcnow()
                capture(session, req, "update", t)
        reservations.release_order(session, order, t)
        previous, agreed = {}, {}
        for ln in session.execute(select(SalesOrderLine).where(
                SalesOrderLine.order_id == order.id)).scalars():
            agreed.setdefault(ln.product_id, set()).add(ln.unit_price)
            if ln.special_details:
                previous[ln.product_id] = session.get(Product, ln.product_id)
            session.delete(ln)
        session.flush()
        # the lens codes wait for the new lines (an id can come back)
        from ..models import LensCode
        for lc in session.execute(select(LensCode).where(
                LensCode.order_id == order.id, LensCode.status == "active")).scalars():
            lc.so_line_id = None
            capture(session, lc, "update", t)
        if own_frame is not None:
            order.is_customer_own_frame = bool(own_frame)
            order.cof_details = str(own_frame_details or "").strip()[:300] if own_frame else ""
        order.customer_id = customer_id
        order.expected_date = expected_date
        if order_date:
            order.order_date = order_date
        order.prescription_id = prescription_id or None
        order.patient_id = patient_id
        order.seller_id, order.consultant_id = seller_id, consultant_id
        if note is not None:
            order.note = note
        if seller_name is not None:
            order.seller_name = _name(seller_name)
        if billed_by is not None:
            order.billed_by = _name(billed_by)
        if remarks is not None:
            order.remarks = str(remarks).strip()[:500]
        order.discount = 0.0   # the old order discount now sits in the line discounts
        _add_lines(session, order, lines, previous=previous, agreed=agreed if user is not None else None)
        reservations.sync_shop(session, order, t)
        capture(session, order, "update", t)
        if user is not None:
            discounts.judge_order(session, order, user, before=before, was=was)
    return order


def special_locked(session: Session, line: SalesOrderLine) -> str:
    """Why a line's special order details can no longer change ('' when they can):
    once head office has sent it to a supplier."""
    from ..models import PurchaseOrder
    sent = session.execute(select(PurchaseOrder.number).join(POLine, POLine.po_id == PurchaseOrder.id).where(
        POLine.source_so_line_id == line.id,
        PurchaseOrder.status.not_in(("draft", "cancelled")))).scalars().first()
    return f"head office has ordered it on {sent}" if sent else ""


def complete_special(session: Session, order: SalesOrder, line_id: int, data: dict) -> SalesOrderLine:
    """Fill in a billed line's special order details (index, coating, sizes...)."""
    line = session.get(SalesOrderLine, line_id)
    if line is None or line.order_id != order.id or not line.special_details:
        raise ValueError("that line has no special order details")
    if order.status == "cancelled":
        raise ValueError("this order is cancelled")
    why = special_locked(session, line)
    if why:
        raise ValueError(f"the details cannot change: {why}")
    details = special_orders.complete(special_orders.details_of(line.special_details), data)
    with txn() as t:
        line.special_details = json.dumps(details, ensure_ascii=False)
        if details.get("kind") == "lens" and details.get("ipd"):
            line.rx_pd = str(details["ipd"])[:12]
        if details.get("brand"):
            line.brand = details["brand"][:60]
        capture(session, line, "update", t)
    return line


def details_to_fill(session: Session, order_ids) -> set[int]:
    """Orders (of these) with a special order line still waiting for its details."""
    ids = list(order_ids)
    if not ids:
        return set()
    return {oid for oid, raw in session.execute(select(SalesOrderLine.order_id, SalesOrderLine.special_details)
                                                .where(SalesOrderLine.order_id.in_(ids),
                                                       SalesOrderLine.special_details != ""))
            if special_orders.incomplete(raw)}


# till sales once made a completed order of their own, marked with this note
POS_NOTE = "POS sale "


def add_advance(session: Session, *, shop_id: int, customer_id: int,
                amount: float, method: str = "cash", note: str = "",
                user_id: int | None = None, order_id: int | None = None) -> CustomerAdvance:
    """Money in from a customer ahead of any invoice: dr cash/bank, cr deposits.

    order_id scopes the deposit to one sales order; on delivery that order's
    advances are consumed before the customer's other open deposits.
    """
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("advance amount must be positive")
    if not session.get(Customer, customer_id):
        raise ValueError("customer not found")
    when = datetime.utcnow()
    with txn() as t:
        adv = CustomerAdvance(
            customer_id=customer_id, shop_id=shop_id, order_id=order_id,
            amount=amount, note=note or f"Advance ({method})", created_at=when,
            method=method,
        )
        session.add(adv)
        session.flush()
        acc = PAY_ACC.get(method, "1100")
        accounting.post(
            session,
            f"Customer advance {adv.id} ({note})" if note else f"Customer advance {adv.id}",
            [(acc, amount, 0), ("2140", 0, amount)],
            source="advance", ref_type="customer_advance", ref_id=adv.id,
            ref_uuid=adv.uuid, shop_id=shop_id, date=when, user_id=user_id or 0,
            needs_shift=order_id is None,
        )
        capture(session, adv, "insert", t)
    return adv


def advance_balance(session: Session, customer_id: int) -> float:
    rows = session.execute(select(CustomerAdvance)
                           .where(CustomerAdvance.customer_id == customer_id)).scalars().all()
    return round(sum(a.amount - a.applied - a.refunded for a in rows), 2)


def settle_receivable(session: Session, *, sale_id: int, amount: float,
                      method: str = "cash", reference: str = "",
                      user_id: int | None = None,
                      when: datetime | None = None) -> "Payment":
    """Record money received against an invoiced sale: inserts the Payment,
    posts dr cash/bank / cr AR, and advances the Receivable to 'paid' when
    the balance reaches zero. Shared by the /payments router and the demo
    generator so credit sales settle identically in both."""
    from . import accounting
    from ..models import Payment, Receivable, Sale

    sale = session.get(Sale, sale_id)
    if not sale:
        raise ValueError("sale not found")
    if method == "credit":
        raise ValueError("credit is not a payment method here")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("amount must be positive")
    when = when or datetime.utcnow()
    pays = session.execute(select(Payment).where(Payment.sale_id == sale_id)).scalars().all()
    rec = session.execute(select(Receivable).where(
        Receivable.sale_id == sale_id).limit(1)).scalar_one_or_none()
    open_amt = round((rec.amount - rec.paid) if rec else
                     (sale.total - sum(p.amount for p in pays)), 2)
    if amount > open_amt + 0.009:
        raise ValueError(f"overpayment: open balance is {open_amt:.2f}")

    pay = Payment(sale_id=sale_id, method=method, amount=amount,
                  reference=reference or "")
    session.add(pay)
    session.flush()
    methods = sorted({p.method for p in pays} | {pay.method})
    sale.payment_method = "mixed" if len(methods) > 1 else methods[0]
    acc = PAY_ACC.get(method, "1100")
    accounting.post(
        session, f"Payment received on {sale.number or sale.id} ({method})",
        [(acc, amount, 0), ("1200", 0, amount)],
        source="sale_payment", ref_type="sale", ref_id=sale.id,
        ref_uuid=sale.uuid, shop_id=sale.shop_id, date=when, user_id=user_id or 0,
        needs_shift=sale.order_id is None,
    )
    if rec:
        rec.paid = round(rec.paid + amount, 2)
        if rec.paid >= rec.amount - 0.009:
            rec.status = "paid"
    return pay


def refund_advance(session: Session, adv_id: int, user_id: int | None = None,
                   method: str = "cash") -> CustomerAdvance:
    """Give back what is left of an advance, in cash unless said otherwise."""
    adv = session.get(CustomerAdvance, adv_id)
    if not adv:
        raise ValueError("advance not found")
    bal = round(adv.amount - adv.applied - adv.refunded, 2)
    if bal <= 0:
        raise ValueError("nothing left to refund")
    when = datetime.utcnow()
    with txn() as t:
        adv.refunded = round(adv.refunded + bal, 2)
        accounting.post(
            session, f"Advance refund {adv.id}",
            [("2140", bal, 0), (PAY_ACC.get(method, "1100"), 0, bal)],
            source="advance_refund", ref_type="customer_advance",
            ref_id=adv.id, ref_uuid=adv.uuid, shop_id=adv.shop_id,
            date=when, user_id=user_id or 0, needs_shift=adv.order_id is None,
        )
        capture(session, adv, "update", t)
    return adv


def _apply_advances(session: Session, sale: Sale, shop_id: int,
                    user_id: int | None) -> float:
    """Consume the customer's advance balance against this invoice's AR.

    Advances scoped to the invoice's sales order are consumed first
    (oldest first), then the customer's other open deposits (oldest first),
    but never money held for another order that is still open.
    JE: dr 2140 (deposit) / cr 1200 (AR). The open Receivable row is
    reduced by the applied amount so AR ageing shows the true balance.
    Returns the amount applied.
    """
    if not sale.customer_id:
        return 0.0
    open_rows = _usable_advances(session, sale.customer_id, sale.order_id)
    use = round(min(sum(_free(a) for a in open_rows), sale.total), 2)
    if use <= 0.009:
        return 0.0
    when = datetime.utcnow()
    left = use
    for adv in open_rows:
        if left <= 0.009:
            break
        free = round(adv.amount - adv.applied - adv.refunded, 2)
        if free <= 0:
            continue
        take = round(min(free, left), 2)
        adv.applied = round(adv.applied + take, 2)
        adv.sale_id = sale.id
        left = round(left - take, 2)
    use = round(use - left, 2)  # actually applied
    accounting.post(
        session, f"Advance applied to {sale.number}",
        [("2140", use, 0), ("1200", 0, use)],
        source="advance_apply", ref_type="sale", ref_id=sale.id,
        ref_uuid=sale.uuid, shop_id=shop_id, date=when, user_id=user_id or 0,
    )
    # keep the AR open item in step with the credited receivable
    rec = session.execute(select(Receivable).where(
        Receivable.sale_id == sale.id, Receivable.status != "paid")
        .limit(1)).scalar_one_or_none()
    if rec:
        rec.amount = round(max(rec.amount - use, 0.0), 2)
        if rec.amount <= 0.009 and rec.paid >= rec.amount - 0.009:
            rec.status = "paid"
        capture(session, rec, "update")
    return use


def deliver_order(session: Session, order_id: int, qtys: dict[int, float],
                  user_id: int | None = None, when: datetime | None = None) -> Sale:
    """Invoice (and ship) the given quantities, consuming advance balance.

    qtys maps SalesOrderLine.id -> delivered-now quantity.
    """
    from . import sales as sales_svc
    order = session.get(SalesOrder, order_id)
    if not order:
        raise ValueError("order not found")
    if order.status in ("cancelled", "completed"):
        raise ValueError(f"order is {order.status}")
    if discounts.hold_reason(order):
        raise ValueError(f"this order cannot be delivered: {discounts.hold_reason(order)}")
    when = when or datetime.utcnow()
    with txn() as t:
        lines = session.execute(select(SalesOrderLine)
                                .where(SalesOrderLine.order_id == order_id)).scalars().all()
        items, delivered_any = [], False
        for ln in lines:
            q = round(float(qtys.get(ln.id, 0) or 0), 2)
            if q <= 0:
                continue
            if q > round(ln.qty - ln.delivered_qty, 2) + 1e-6:
                raise ValueError(f"cannot deliver more than ordered on line {ln.id}")
            pro_disc = round((ln.discount or 0.0) * (q / ln.qty), 2) if ln.qty else 0.0
            items.append({"product_id": ln.product_id, "qty": q,
                          "unit_price": ln.unit_price, "discount": pro_disc,
                          "tax_rate": ln.tax_rate, "incl_tax": bool(ln.incl_tax), "hsn_code": ln.hsn_code,
                          "rx": {"eye": ln.rx_eye, "sph": ln.rx_sph,
                                 "cyl": ln.rx_cyl, "axis": ln.rx_axis,
                                 "add": ln.rx_add},
                          "note": " · ".join(x for x in (
                              ln.brand, ln.model, ln.colour, ln.size) if x)})
            delivered_any = True
        if not delivered_any:
            raise ValueError("nothing to deliver")
        # proportionate header discount so the invoice ties to the order value
        ratio = sum(i["qty"] * i["unit_price"] for i in items) / max(
            sum(l.qty * l.unit_price for l in lines), 1e-9)
        head_disc = 0.0 if disc_in_lines(order) else round(order.discount * ratio, 2)
        sale = sales_svc.create_sale(
            session, shop_id=order.shop_id, cashier_id=user_id or 0, items=items,
            payments=[], customer_id=order.customer_id, discount=head_disc,
            when=when, seller_id=order.seller_id, consultant_id=order.consultant_id,
            prescription_id=order.prescription_id,
        )
        sale.order_id = order.id
        # consume advance balance against this invoice
        applied = _apply_advances(session, sale, order.shop_id, user_id)
        if applied:
            session.add(AdvanceAllocation(
                shop_id=order.shop_id, customer_id=order.customer_id or 0,
                sale_id=sale.id, amount=-applied, method="apply",
                note=f"Applied to {sale.number}", created_by=user_id,
                created_at=when,
            ))
        # update delivered quantities + order status
        reservations.consume(session, order, {ln.id: round(float(qtys.get(ln.id, 0) or 0), 2)
                                              for ln in lines if float(qtys.get(ln.id, 0) or 0) > 0}, t)
        for ln in lines:
            q = round(float(qtys.get(ln.id, 0) or 0), 2)
            if q > 0:
                ln.delivered_qty = round(ln.delivered_qty + q, 2)
        total_qty = sum(l.qty for l in lines)
        done_qty = sum(min(l.delivered_qty, l.qty) for l in lines)
        if total_qty and done_qty >= total_qty - 1e-6:
            order.status, order.delivery_status = "completed", "delivered"
            order.delivered_at = when
            order.workflow_stage = "delivered"
            reservations.release_order(session, order, t)
            job = order_lab_job(session, order.id)
            if job and job.status not in ("delivered", "cancelled"):
                job.status, job.delivered_at = "delivered", when
                capture(session, job, "update", t)
        else:
            order.status, order.delivery_status = "partial", "partial"
        visits.order_changed(session, order, t)
        order.amount_paid = round((order.amount_paid or 0) + sale.total, 2)
        capture(session, order, "update", t)
        if order.status != "completed":
            session.flush()
            reservations.sync_shop(session, order, t)
    return sale


def split_block(session: Session, order: SalesOrder) -> str:
    """Why an order cannot be split, or '' when it can."""
    if order.status not in ("open", "partial"):
        return f"the order is {order.status}"
    if (order.note or "").startswith(POS_NOTE):
        return "a till sale cannot be split"
    if not disc_in_lines(order):
        return "it was made before discounts came off each line"
    return ""


def fixed_lines(session: Session, order: SalesOrder) -> dict[int, str]:
    """Lines that must stay on their order: head office is already getting
    goods for them, and those goods are booked to this order."""
    from ..models import POLine, PurchaseOrder, StockRequest, StockRequestLine
    out = {}
    for line_id, number in session.execute(
            select(StockRequestLine.so_line_id, StockRequest.number)
            .join(StockRequest, StockRequest.id == StockRequestLine.request_id)
            .where(StockRequest.order_id == order.id,
                   StockRequest.status.not_in(("cancelled", "rejected")))):
        if line_id:
            out[line_id] = f"head office request {number}"
    for line_id, number in session.execute(
            select(POLine.source_so_line_id, PurchaseOrder.number)
            .join(PurchaseOrder, PurchaseOrder.id == POLine.po_id)
            .where(PurchaseOrder.status != "cancelled", POLine.source_so_line_id.in_(
                select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)))):
        if line_id:
            out.setdefault(line_id, f"purchase order {number}")
    return out


def _line_amounts(ln: SalesOrderLine, qty: float, disc: float) -> None:
    amt = pricing.amounts(qty, ln.unit_price, disc, ln.tax_rate, bool(ln.incl_tax))
    ln.qty, ln.discount, ln.line_total = qty, amt["disc"], amt["total"]


def _retotal(session: Session, order: SalesOrder) -> None:
    sub = tax = 0.0
    for ln in session.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars():
        a = pricing.line_amounts(ln)
        sub, tax = sub + a["net"], tax + a["tax"]
    order.subtotal, order.tax, order.total = round(sub, 2), round(tax, 2), round(sub + tax, 2)
    order.discount = 0.0


def split_order(session: Session, order: SalesOrder, moves: dict[int, float],
                user_id: int | None = None) -> SalesOrder:
    """Move some lines (or part of their quantity) to a new order for the same
    customer, e.g. a second pair to bill or deliver apart. Each part keeps its
    discount. Money held on the order beyond what is left to bill on it goes
    with the new order. The lab job and head office requests stay."""
    why = split_block(session, order)
    if why:
        raise ValueError(f"this order cannot be split: {why}")
    lines = {l.id: l for l in session.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order.id).order_by(SalesOrderLine.id)).scalars()}
    fixed = fixed_lines(session, order)
    picked = []
    for lid, raw in moves.items():
        ln = lines.get(int(lid))
        q = round(float(raw or 0), 2)
        if ln is None:
            raise ValueError("that line is not on this order")
        if q <= 0:
            continue
        left = round(ln.qty - (ln.delivered_qty or 0), 2)
        if q > left + 1e-6:
            raise ValueError(f"only {left:g} of {ln.description} is still to deliver")
        if ln.id in fixed:
            raise ValueError(f"{ln.description} stays on this order: {fixed[ln.id]} is for it")
        picked.append((ln, q))
    if not picked:
        raise ValueError("enter how many of each line go to the new order")
    stays = sum(l.qty - (l.delivered_qty or 0) for l in lines.values()) - sum(q for _, q in picked)
    if stays <= 1e-6 and not any((l.delivered_qty or 0) > 0 for l in lines.values()):
        raise ValueError("that is the whole order — leave at least one item on it")
    held_before = order_money(session, order)["held"]
    with txn() as t:
        new = SalesOrder(
            number=next_order_number(session, order.shop_id), shop_id=order.shop_id,
            customer_id=order.customer_id, patient_id=order.patient_id,
            prescription_id=order.prescription_id, seller_id=order.seller_id,
            consultant_id=order.consultant_id, disc_state=order.disc_state,
            disc_ok_pct=order.disc_ok_pct, expected_date=order.expected_date,
            order_date=order.order_date, note=f"Split from {order.number}"[:300],
            seller_name=order.seller_name, billed_by=order.billed_by, remarks=order.remarks,
            created_by=user_id, status="open")
        session.add(new)
        session.flush()
        from ..models import StockReservation
        for ln, q in picked:
            if q >= ln.qty - 1e-6 and not (ln.delivered_qty or 0):
                ln.order_id = new.id          # the whole line moves, and what is held for it
                for res in session.execute(select(StockReservation).where(
                        StockReservation.so_line_id == ln.id, StockReservation.status == "active")).scalars():
                    res.order_id = new.id
                    capture(session, res, "update", t)
                continue
            part = round((ln.discount or 0) * q / ln.qty, 2) if ln.qty else 0.0
            copy = SalesOrderLine(**{c.name: getattr(ln, c.name) for c in SalesOrderLine.__table__.columns
                                     if c.name not in ("id", "order_id")})
            copy.order_id, copy.delivered_qty = new.id, 0.0
            _line_amounts(copy, q, part)
            _line_amounts(ln, round(ln.qty - q, 2), round((ln.discount or 0) - part, 2))
            session.add(copy)
        session.flush()
        _retotal(session, order)
        _retotal(session, new)
        new.amount_paid = 0.0
        lines_now = list(session.execute(select(SalesOrderLine).where(
            SalesOrderLine.order_id == order.id)).scalars())
        if lines_now and all((l.delivered_qty or 0) >= l.qty - 1e-6 for l in lines_now):
            order.status, order.delivery_status = "completed", "delivered"
            order.delivered_at = datetime.utcnow()
        session.flush()
        # money held beyond what is left to bill here goes to the new order
        extra = round(held_before - max(order.total - (order.amount_paid or 0), 0.0)
                      if order.status in ("open", "partial") else held_before, 2)
        extra = min(extra, new.total)
        if extra > 0.009:
            for adv in sorted(session.execute(select(CustomerAdvance).where(
                    CustomerAdvance.order_id == order.id)).scalars(), key=lambda a: -a.id):
                free = _free(adv)
                if free <= 0.009 or extra <= 0.009:
                    continue
                take = round(min(free, extra), 2)
                if take >= adv.amount - adv.applied - adv.refunded - 0.009 and not adv.applied and not adv.refunded:
                    adv.order_id = new.id
                else:
                    # part of a payment: the rest of it moves as its own row (no new money)
                    adv.amount = round(adv.amount - take, 2)
                    moved = CustomerAdvance(customer_id=adv.customer_id, shop_id=adv.shop_id,
                                            order_id=new.id, amount=take, method=adv.method,
                                            note=f"{adv.note} (moved from {order.number})"[:200],
                                            created_at=adv.created_at)
                    session.add(moved)
                    session.flush()
                    capture(session, moved, "insert", t)
                capture(session, adv, "update", t)
                extra = round(extra - take, 2)
        visits.order_changed(session, order, t)
        new.workflow_stage = order.workflow_stage if order.workflow_stage != "delivered" else "draft"
        new.is_customer_own_frame, new.cof_details = order.is_customer_own_frame, order.cof_details
        capture(session, order, "update", t)
        capture(session, new, "insert", t)
        session.flush()
        reservations.sync_shop(session, order, t)
        reservations.sync_shop(session, new, t)
    return new


def cancel_order(session: Session, order_id: int, user_id: int | None = None) -> SalesOrder:
    order = session.get(SalesOrder, order_id)
    if not order:
        raise ValueError("order not found")
    if order.status == "cancelled":
        return order
    lines = session.execute(select(SalesOrderLine)
                            .where(SalesOrderLine.order_id == order_id)).scalars().all()
    if any((l.delivered_qty or 0) > 0 for l in lines):
        raise ValueError("order has deliveries — refund the invoice instead")
    with txn() as t:
        order.status = "cancelled"
        reservations.release_order(session, order, t)
        visits.order_changed(session, order, t)
        discounts.drop_requests(session, order, t)
        job = order_lab_job(session, order.id)
        if job and job.status != "delivered":
            job.status = "cancelled"
            capture(session, job, "update", t)
        if order.quotation_id:
            q = session.get(Quotation, order.quotation_id)
            if q and q.status == "won":
                q.status = "open"
        capture(session, order, "update", t)
        # stock the head office has not sent yet is no longer needed
        from .stock_requests import OPEN, _drop_draft, _no_lenses_bought, for_order
        for req in for_order(session, order.id):
            if req.status in OPEN:
                _drop_draft(session, req, t)
                _no_lenses_bought(session, req, t)
                req.status, req.reply = "cancelled", (req.reply or "Sales order cancelled")
                req.handled_by, req.handled_at = user_id, datetime.utcnow()
                capture(session, req, "update", t)
    return order
