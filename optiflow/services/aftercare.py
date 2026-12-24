"""After the glasses are delivered, and cancelling an order in progress.

Within the adaptation window (company setting, 30 days unless set):
- a frame that sits wrong is adjusted free at the shop (a closed service ticket);
- a power complaint gets a free recheck with the doctor; once the doctor has
  written the new power, a free remake order goes to head office with it;
- a lens or coating defect gets a free warranty remake with the same power.
A remake order is linked to the original, costs the customer nothing and
reuses the customer's frame (it is marked as their own frame).

An order head office or the lab has already started on is not cancelled by
the shop alone: the shop asks, head office approves (with a fee for lenses
already cut, kept from the money paid) or refuses.
"""
from __future__ import annotations

import json

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (CustomerAdvance, LabJob, Prescription, Product, PurchaseOrder, Sale, SalesOrder,
                      SalesOrderLine, ServiceTicket, StockRequest, Transfer, Visit, Warranty)
from . import accounting, notices
from .common import next_number
from .sync_capture import capture, txn

KINDS = {"doctor_remake": "Doctor remake", "warranty_remake": "Warranty remake"}
# the stages at which head office or the lab has already spent on the order
STARTED = ("sourcing", "inward_qc", "sent_to_lab", "outward_qc", "in_transit_to_branch", "ready_for_pickup")
FEE_ACCOUNT = "4100"   # sales: a fee kept for cut lenses is the shop's income


# --------------------------------------------------------------- window
def window_days() -> int:
    from .company import company
    try:
        return max(int(str(company().get("adaptation_window_days") or "30").strip()), 0)
    except ValueError:
        return 30


def window(order: SalesOrder) -> dict:
    """Whether the order is still in its adaptation window."""
    days = window_days()
    if order.status != "completed" or not order.delivered_at:
        return {"open": False, "days": days, "ends": None, "left": 0, "delivered": False}
    ends = order.delivered_at + timedelta(days=days)
    left = (ends.date() - datetime.utcnow().date()).days
    return {"open": left >= 0, "days": days, "ends": ends, "left": max(left, 0), "delivered": True}


def _delivered(order: SalesOrder) -> None:
    if order.status != "completed":
        raise ValueError("this is for glasses already delivered")


def sale_of(session: Session, order: SalesOrder) -> Sale | None:
    return session.execute(select(Sale).where(Sale.order_id == order.id).order_by(Sale.id)).scalars().first()


# ---------------------------------------------------------- 1. alignment
def alignment(session: Session, order: SalesOrder, note: str, user_id: int | None) -> ServiceTicket:
    """Frame sits wrong: adjusted free at the shop, there and then."""
    _delivered(order)
    sale = sale_of(session, order)
    now = datetime.utcnow()
    t_ = ServiceTicket(number=next_number(session, ServiceTicket, "SVC"), customer_id=order.customer_id or 0,
                       sale_id=sale.id if sale else None, shop_id=order.shop_id, ticket_type="adjustment",
                       description=(f"Free adjustment at the shop, order {order.number}"
                                    + (f": {note}" if note else ""))[:200],
                       status="closed", is_warranty=True, charge=0.0, closed_at=now)
    with txn() as t:
        session.add(t_)
        session.flush()
        capture(session, t_, "insert", t)
    return t_


# ------------------------------------------------------------ 2. recheck
def rechecks(session: Session, order: SalesOrder) -> list[Visit]:
    return list(session.execute(select(Visit).where(Visit.recheck_order_id == order.id)
                                .order_by(Visit.id)).scalars())


def recheck(session: Session, order: SalesOrder, complaint: str, user_id: int | None) -> Visit:
    """A power complaint: the patient joins the queue for a free test and the
    doctor; the visit is tied to the order."""
    from .customers import holder_patient
    _delivered(order)
    if not order.customer_id:
        raise ValueError("the order has no customer to recheck")
    if not window(order)["open"]:
        raise ValueError(f"the {window_days()}-day window after delivery is over")
    open_one = next((v for v in rechecks(session, order) if v.stage in ("test", "doctor", "shop")), None)
    if open_one:
        raise ValueError(f"a recheck is already waiting (token {open_one.token})")
    from ..models import Customer
    patient_id = order.patient_id or holder_patient(session, session.get(Customer, order.customer_id)).id
    from sqlalchemy import func
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with txn() as t:
        token = session.execute(select(func.max(Visit.token)).where(
            Visit.shop_id == order.shop_id, Visit.created_at >= today)).scalar() or 0
        v = Visit(token=token + 1, shop_id=order.shop_id, customer_id=order.customer_id, patient_id=patient_id,
                  stage="test", recheck_order_id=order.id, created_by=user_id,
                  reason=(f"Free recheck after {order.number}" + (f": {complaint}" if complaint else ""))[:200])
        session.add(v)
        session.flush()
        capture(session, v, "insert", t)
    return v


def new_power(session: Session, order: SalesOrder) -> Prescription | None:
    """The prescription the doctor wrote at the order's free recheck."""
    for v in reversed(rechecks(session, order)):
        if v.prescription_id and v.stage in ("shop", "ordered", "done"):
            return session.get(Prescription, v.prescription_id)
    return None


# ------------------------------------------------------------ 3. remakes
def _lens_lines(session: Session, order: SalesOrder) -> list[SalesOrderLine]:
    from .tax_categories import Lookup
    look = Lookup(session)
    return [ln for ln in session.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)
                                         .order_by(SalesOrderLine.id)).scalars()
            if ln.rx_sph is not None or ln.rx_cyl is not None or look.has_power(session.get(Product, ln.product_id))]


def _eye_power(rx: Prescription, eye: str) -> dict:
    if eye == "os":
        return {"rx_sph": rx.left_sphere, "rx_cyl": rx.left_cylinder, "rx_axis": rx.left_axis, "rx_add": rx.left_add}
    return {"rx_sph": rx.right_sphere, "rx_cyl": rx.right_cylinder, "rx_axis": rx.right_axis, "rx_add": rx.right_add}


def remakes(session: Session, order: SalesOrder) -> list[SalesOrder]:
    return list(session.execute(select(SalesOrder).where(SalesOrder.parent_order_id == order.id)
                                .order_by(SalesOrder.id)).scalars())


def remake_order(session: Session, order: SalesOrder, kind: str, reason: str,
                 user_id: int | None) -> SalesOrder:
    """A free order for new lenses in the customer's frame, linked to the
    original, straight to head office."""
    from .orders import create_sales_order
    from .stock_requests import request_for_order
    _delivered(order)
    if kind not in KINDS:
        raise ValueError("pick the kind of remake")
    if not window(order)["open"] and kind == "doctor_remake":
        raise ValueError(f"the {window_days()}-day window after delivery is over")
    reason = " ".join(str(reason or "").split())[:300]
    if kind == "warranty_remake" and not reason:
        raise ValueError("say what is wrong with the lenses")
    if any(r.remake_type == kind and r.status in ("open", "partial") for r in remakes(session, order)):
        raise ValueError("a remake of this kind is already in progress for the order")
    lenses = _lens_lines(session, order)
    if not lenses:
        raise ValueError("the order has no lenses to remake")
    rx = None
    if kind == "doctor_remake":
        rx = new_power(session, order)
        if rx is None:
            raise ValueError("the doctor has not written the new power at the recheck yet")
    lines = []
    for ln in lenses:
        eyes = ("od", "os") if ln.rx_eye == "ou" and rx is not None and _eye_power(rx, "od") != _eye_power(rx, "os") \
            else (ln.rx_eye,)
        for eye in eyes:
            power = _eye_power(rx, eye or "od") if rx is not None else {
                "rx_sph": ln.rx_sph, "rx_cyl": ln.rx_cyl, "rx_axis": ln.rx_axis, "rx_add": ln.rx_add}
            lines.append({"product_id": ln.product_id, "qty": ln.qty / len(eyes), "unit_price": 0,
                          "description": ln.description, "rx_eye": eye, "rx_pd": ln.rx_pd,
                          "special": json.loads(ln.special_details) if ln.special_details else None,
                          "force_order": True, **power})
    with txn() as t:
        new = create_sales_order(
            session, shop_id=order.shop_id, customer_id=order.customer_id, lines=lines, user_id=user_id,
            note=f"{KINDS[kind]} of {order.number}" + (f": {reason}" if reason else ""),
            prescription_id=rx.id if rx is not None else order.prescription_id, patient_id=order.patient_id,
            lab_name="Head office lab", own_frame=True,
            own_frame_details=f"The frame from order {order.number}",
            remake_of=order, remake_type=kind, remake_reason=reason)
        if kind == "warranty_remake":
            _claim_warranty(session, order, reason, t)
    request_for_order(session, new, user_id, note=f"{KINDS[kind]} of {order.number}")
    from .workflow import set_stage
    set_stage(session, new, "submitted_to_ho")
    return new


def _claim_warranty(session: Session, order: SalesOrder, reason: str, t) -> None:
    sale = sale_of(session, order)
    if sale is None:
        return
    w = session.execute(select(Warranty).where(Warranty.sale_id == sale.id, Warranty.kind == "lens",
                                               Warranty.status == "active")).scalars().first()
    if w is not None:
        w.status = "claimed"
        w.notes = (f"Remade: {reason} · " + (w.notes or ""))[:200]
        capture(session, w, "update", t)


# ---------------------------------------------------------- cancellation
def needs_approval(session: Session, order: SalesOrder) -> bool:
    """Head office or the lab has already spent on it."""
    from .orders import order_lab_job
    if order.workflow_stage in STARTED:
        return True
    job = order_lab_job(session, order.id)
    return bool(job and job.status in ("surfaced", "edged", "fitted", "ready"))


def ask_cancel(session: Session, order: SalesOrder, reason: str, user_id: int | None) -> bool:
    """The shop asks to cancel. Returns True when it went to head office to
    approve, False when it was cancelled at once."""
    from .orders import cancel_order
    reason = " ".join(str(reason or "").split())[:300]
    if order.status not in ("open", "partial"):
        raise ValueError(f"the order is {order.status}")
    if order.cancel_state == "pending_ho":
        raise ValueError("head office has not answered the last request to cancel yet")
    if not needs_approval(session, order):
        cancel_order(session, order.id, user_id)
        return False
    if not reason:
        raise ValueError("say why the customer cancels; head office approves it")
    if any((ln.delivered_qty or 0) > 0 for ln in session.execute(
            select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars()):
        raise ValueError("order has deliveries — refund the invoice instead")
    from .stock_requests import head_office_shop
    with txn() as t:
        order.cancel_state, order.cancel_reason = "pending_ho", reason
        capture(session, order, "update", t)
    notices.post(session, shop_id=head_office_shop(session).id, kind="cancel_request", user_id=user_id,
                 title=f"Cancel? {order.number}", body=f"The shop asks to cancel {order.number}: {reason}",
                 link="/head-office#cancellations")
    return True


def _held(session: Session, order: SalesOrder) -> list[CustomerAdvance]:
    return [a for a in session.execute(select(CustomerAdvance).where(
        CustomerAdvance.order_id == order.id).order_by(CustomerAdvance.id)).scalars()
        if round(a.amount - a.applied - a.refunded, 2) > 0.009]


def approve_cancel(session: Session, order: SalesOrder, *, fee: float, method: str, reply: str,
                   user_id: int | None) -> dict:
    """Head office agrees: the fee for cut lenses is kept as income, the rest of
    the money paid goes back, holds end, requests stop, open purchase orders and
    parcels are flagged, the lab job is cancelled."""
    from .orders import COLLECT_METHODS, PAY_ACC, cancel_order
    from .stock_requests import for_order, head_office_shop
    if order.cancel_state != "pending_ho":
        raise ValueError("the shop has not asked to cancel this order")
    if method not in COLLECT_METHODS:
        raise ValueError("pick how the money goes back")
    try:
        fee = round(float(fee or 0), 2)
    except (TypeError, ValueError):
        raise ValueError("enter the fee as a number")
    advs = _held(session, order)
    held = round(sum(a.amount - a.applied - a.refunded for a in advs), 2)
    max_fee = round(max(float(order.total or 0), held), 2)
    if fee < 0 or fee > max_fee + 0.009:
        raise ValueError(f"the fee can be 0 to {max_fee:.2f} (the order total)")
    ho = head_office_shop(session)
    # what is already on the way cannot be stopped from here: head office is told
    open_pos, moving = [], []
    for req in for_order(session, order.id):
        po = session.get(PurchaseOrder, req.po_id) if req.po_id else None
        if req.status == "ordered" and po and po.status in ("submitted", "partial"):
            open_pos.append(po)
        if req.status == "sent" and req.transfer_id:
            tr = session.get(Transfer, req.transfer_id)
            if tr and tr.status == "in_transit":
                moving.append(tr)
    for tr in session.execute(select(Transfer).where(Transfer.order_id == order.id,
                                                     Transfer.status == "in_transit")).scalars():
        if tr not in moving:
            moving.append(tr)
    refunded, left_fee = 0.0, fee
    when = datetime.utcnow()
    with txn() as t:
        for a in advs:
            bal = round(a.amount - a.applied - a.refunded, 2)
            keep = round(min(left_fee, bal), 2)
            back = round(bal - keep, 2)
            left_fee = round(left_fee - keep, 2)
            lines = [("2140", bal, 0)]
            if keep > 0:
                lines.append((FEE_ACCOUNT, 0, keep))
            if back > 0:
                lines.append((PAY_ACC.get(method, "1100"), 0, back))
            a.refunded = round(a.refunded + back, 2)
            a.applied = round(a.applied + keep, 2)
            accounting.post(session, f"Cancel {order.number}: " + (f"fee {keep:.2f}, " if keep else "")
                            + f"refund {back:.2f}", lines, source="order_cancel", ref_type="customer_advance",
                            ref_id=a.id, ref_uuid=a.uuid, shop_id=a.shop_id, date=when, user_id=user_id or 0,
                            needs_shift=False)
            capture(session, a, "update", t)
            refunded = round(refunded + back, 2)
        if left_fee > 0.009:
            # more fee than was paid: the customer owes the rest
            accounting.post(
                session,
                f"Cancel {order.number}: unpaid cut-lens fee {left_fee:.2f}",
                [("1200", left_fee, 0), (FEE_ACCOUNT, 0, left_fee)],
                source="order_cancel", ref_type="sales_order",
                ref_id=order.id, ref_uuid=order.uuid, shop_id=order.shop_id,
                date=when, user_id=user_id or 0,
            )
        order.cancel_state, order.cut_lens_fee = "approved", fee
        order.cancel_reason = (order.cancel_reason + (f" · Head office: {reply.strip()}" if reply and reply.strip() else ""))[:300]
        capture(session, order, "update", t)
    cancel_order(session, order.id, user_id)
    job = session.execute(select(LabJob).where(LabJob.order_id == order.id)).scalars().first()
    if open_pos or moving:
        bits = [f"PO {po.number}" for po in open_pos] + [f"transfer {tr.number}" for tr in moving]
        notices.post(session, shop_id=ho.id, kind="urgent", user_id=user_id,
                     title=f"URGENT: cancelled order {order.number} still has goods on the way",
                     body="Stop or redirect: " + ", ".join(bits) + ". The goods are no longer for this order.",
                     link="/head-office#incoming")
    notices.post(session, shop_id=order.shop_id, kind="cancel_answer", user_id=user_id,
                 title=f"Cancellation approved: {order.number}",
                 body=(f"Fee kept for cut lenses: {fee:.2f}. " if fee else "")
                 + (f"Balance fee due from customer: {left_fee:.2f}. " if left_fee > 0.009 else "")
                 + f"Refunded {refunded:.2f} by {method}." + (f" {reply.strip()}" if reply and reply.strip() else ""),
                 link=f"/orders/{order.id}")
    return {"refunded": refunded, "fee": fee, "flagged": len(open_pos) + len(moving),
            "job": job.status if job else ""}


def reject_cancel(session: Session, order: SalesOrder, reply: str, user_id: int | None) -> None:
    if order.cancel_state != "pending_ho":
        raise ValueError("the shop has not asked to cancel this order")
    reply = " ".join(str(reply or "").split())[:300]
    if not reply:
        raise ValueError("say why, so the shop can tell the customer")
    with txn() as t:
        order.cancel_state = "rejected"
        order.cancel_reason = (order.cancel_reason + f" · Not approved: {reply}")[:300]
        capture(session, order, "update", t)
    notices.post(session, shop_id=order.shop_id, kind="cancel_answer", user_id=user_id,
                 title=f"Cancellation not approved: {order.number}", body=reply, link=f"/orders/{order.id}")
