"""Quality checks on the way from supplier to customer.

1. Inward, at head office, as raw goods arrive on a purchase order: uncut
   lenses (power, index, coating, no factory scratches) and frames (model,
   colour, size, hinges). Pass: the goods are paired with the job sheet and
   go to the lab (or, with no lab work, may be dispatched). Fail: they go back
   to the supplier and a replacement is asked for; the order waits.
2. Outward, after the lab has fitted the lenses: the finished glasses on the
   lensometer against what was ordered, and by eye (edges, scratches,
   alignment). Fail: the job goes back to the lab (remake or re-edge) and the
   count of remakes goes up. Pass: head office dispatches them to the shop
   with a barcode tag; a shop's own lab marks them ready.
3. Branch transit, as the parcel reaches the shop: intact, it is received and
   the customer is told the glasses are ready; damaged, it goes back to head
   office for a fix and head office is told.
"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Customer, LabJob, MessageLog, Prescription, Product, QualityCheck, SalesOrder,
                      SalesOrderLine, Shop, StockRequest, Transfer)
from . import notices
from .sync_capture import capture, txn
from .workflow import set_stage

LENS_CHECKS = [("power", "Uncut lens power is as ordered"), ("index", "Lens index is right"),
               ("coating", "Coating is right"), ("no_scratch", "No scratches from the factory")]
FRAME_CHECKS = [("model", "Exact model"), ("colour", "Colour is right"), ("size", "Size is right"),
                ("hinge", "Hinges and screws are sound")]
OTHER_CHECKS = [("item", "Right item and quantity"), ("no_damage", "No damage")]
OUTWARD_CHECKS = [("edge_polish", "Edges polished"), ("no_scratch", "No scratches from fitting"),
                  ("alignment", "Frame balanced and aligned")]
REMAKE = {"lenses": "Remake the lenses", "edging": "Re-edge or refit the same lenses"}


# ------------------------------------------------------------------ helpers
def _latest(session: Session, **where) -> QualityCheck | None:
    stmt = select(QualityCheck)
    for k, v in where.items():
        stmt = stmt.where(getattr(QualityCheck, k) == v)
    return session.execute(stmt.order_by(QualityCheck.id.desc())).scalars().first()


def _save(session: Session, qc: QualityCheck, t) -> QualityCheck:
    session.add(qc)
    session.flush()
    capture(session, qc, "insert", t)
    return qc


def inward_checks(session: Session, req: StockRequest) -> list[tuple[str, str]]:
    """The checklist for a request's goods, by what they are."""
    from .stock_requests import lines_of
    kinds = {session.get(Product, ln.product_id).kind for ln in lines_of(session, req.id)
             if session.get(Product, ln.product_id)}
    out = []
    if kinds & {"lens", "contact_lens"}:
        out += LENS_CHECKS
    if "frame" in kinds:
        out += FRAME_CHECKS
    if not out or kinds - {"lens", "contact_lens", "frame"}:
        out += OTHER_CHECKS
    seen, uniq = set(), []
    for k, label in out:
        if k not in seen:
            seen.add(k)
            uniq.append((k, label))
    return uniq


def inward_state(session: Session, req: StockRequest) -> str:
    """'' not checked yet, else 'passed' or 'failed' (the latest check)."""
    qc = _latest(session, stage="inward", stock_request_id=req.id)
    return "" if qc is None else ("passed" if qc.passed else "failed")


def _ticks_missing(ticks, wanted) -> list[str]:
    return [label for k, label in wanted if k not in ticks]


def _needs_lab(session: Session, order: SalesOrder) -> bool:
    from .tax_categories import Lookup
    if order.is_customer_own_frame:
        return True
    look = Lookup(session)
    return any(ln.rx_sph is not None or ln.rx_cyl is not None or look.has_power(session.get(Product, ln.product_id))
               for ln in session.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars())


# -------------------------------------------------------------- 1. inward
def inward(session: Session, req: StockRequest, *, passed: bool, ticks, reason: str = "",
           failed_lines: dict[int, float] | None = None, user_id: int | None = None,
           return_reason: str = "defect") -> QualityCheck:
    """Check a request's goods as they reach head office.
    failed_lines: request line id -> qty that failed (default: all of it)."""
    from .stock_requests import for_order, head_office_shop, lines_of
    if req.status != "at_ho":
        raise ValueError("these goods are not waiting at head office")
    if inward_state(session, req) == "passed":
        raise ValueError("these goods have already passed their check")
    ticks = set(ticks or ())
    reason = " ".join(str(reason or "").split())[:300]
    wanted = inward_checks(session, req)
    if passed and _ticks_missing(ticks, wanted):
        raise ValueError("tick every check to pass the goods, or fail them: "
                         + ", ".join(_ticks_missing(ticks, wanted)).lower())
    if not passed and not reason:
        raise ValueError("say what is wrong with the goods")
    order = session.get(SalesOrder, req.order_id) if req.order_id else None
    ho = head_office_shop(session)
    with txn() as t:
        qc = _save(session, QualityCheck(
            stage="inward", order_id=req.order_id, stock_request_id=req.id, grn_id=_grn_of(session, req),
            passed=bool(passed), checklist_json=json.dumps(sorted(ticks)), failure_reason=reason,
            checked_by=user_id), t)
    if passed:
        if order is not None:
            to_lab_when_ready(session, order, user_id)
        return qc
    # Branch D: back to the supplier, a replacement is asked for, the order waits
    from . import returns
    from .reservations import _set
    failed_lines = failed_lines or {}
    made = []
    for ln in lines_of(session, req.id):
        q = float(failed_lines.get(ln.id, ln.qty - returns.given_back(session, ln.id)))
        if q <= 1e-9:
            continue
        ret = returns.create(session, shop_id=ho.id, product_id=ln.product_id, qty=q,
                             reason=return_reason if return_reason in returns.LABEL else "defect",
                             wants="replace", note=f"Failed the goods check: {reason}",
                             user_id=user_id, request_line_id=ln.id)
        out = returns.outcomes(session, ret)
        new = returns.accept(session, ret, outcome="supplier" if "supplier" in out else "scrap",
                             replace=True, reply=f"Failed the goods check at head office: {reason}",
                             user_id=user_id)
        made.append(new)
        if ln.so_line_id:
            line = session.get(SalesOrderLine, ln.so_line_id)
            from ..models import StockReservation
            with txn() as t:
                for res in session.execute(select(StockReservation).where(
                        StockReservation.so_line_id == ln.so_line_id, StockReservation.shop_id == ho.id,
                        StockReservation.status == "active")).scalars().all():
                    _set(session, line, res.order_id, ho.id, res.qty - q, t)
    left = [ln for ln in lines_of(session, req.id) if ln.qty - returns.given_back(session, ln.id) > 1e-9]
    with txn() as t:
        if not left:
            req.status = "cancelled"
        req.reply = (f"Failed the goods check: {reason}. Replaced by "
                     + ", ".join(r.number for r in made if r))[:300]
        capture(session, req, "update", t)
        set_stage(session, order, "submitted_to_ho", t, back=True)
    return qc


def to_lab_when_ready(session: Session, order: SalesOrder, user_id: int | None = None) -> LabJob | None:
    """Once every lens and frame for the glasses is at head office and checked
    (a shop's frame sent for fitting included), the job goes to the lab."""
    from .stock_requests import for_order, head_office_shop
    if order.status not in ("open", "partial") or not _needs_lab(session, order):
        return None
    reqs = for_order(session, order.id)
    if not any(r.status == "at_ho" for r in reqs):
        return None
    if any(r.status in ("pending", "ordering", "ordered")
           or (r.status == "at_ho" and inward_state(session, r) != "passed") for r in reqs):
        return None
    ho = head_office_shop(session)
    if order.is_customer_own_frame:
        return _lenses_to_shop_lab(session, order, user_id)
    if session.execute(select(Transfer.id).where(Transfer.order_id == order.id, Transfer.to_shop == ho.id,
                                                 Transfer.status == "in_transit")).first():
        return None   # the shop's frame is still on its way
    return _to_lab(session, order, ho, user_id)


def _lenses_to_shop_lab(session: Session, order: SalesOrder, user_id: int | None) -> LabJob | None:
    """The customer's own frame stays at the shop: head office sends the
    checked lenses there, and the shop's lab fits them."""
    from .orders import make_lab_job, order_lab_job
    from .stock_requests import dispatch_order
    job = order_lab_job(session, order.id)
    if job is None or job.status == "cancelled":
        if not order.customer_id:
            return None
        job = make_lab_job(session, order, lab_name="Shop lab")
    if job.lab_shop_id:
        with txn() as t:
            job.lab_shop_id, job.lab_name = None, "Shop lab"
            capture(session, job, "update", t)
    dispatch_order(session, order, user_id)
    return job


def _grn_of(session: Session, req: StockRequest) -> int | None:
    from ..models import GRN
    if not req.po_id:
        return None
    return session.execute(select(GRN.id).where(GRN.po_id == req.po_id).order_by(GRN.id.desc())).scalars().first()


def _to_lab(session: Session, order: SalesOrder, ho: Shop, user_id: int | None) -> LabJob | None:
    """Everything for the glasses is at head office and checked: the frame,
    the uncut lenses and the job sheet go to the lab together."""
    from .orders import make_lab_job, order_lab_job
    job = order_lab_job(session, order.id)
    if job is not None and job.lab_shop_id == ho.id and job.status != "cancelled":
        set_stage(session, order, "sent_to_lab")   # new lenses for a remake reached the lab
        return job
    if job is None or job.status == "cancelled":
        if not order.customer_id:
            return None
        job = make_lab_job(session, order, lab_name="Head office lab")
    with txn() as t:
        job.lab_name = "Head office lab"
        job.lab_shop_id = ho.id
        capture(session, job, "update", t)
        set_stage(session, order, "sent_to_lab", t)
    return job


# ------------------------------------------------------------- 2. outward
TOL_POWER, TOL_ADD, TOL_PD = 0.13, 0.13, 2.0


def axis_tolerance(cyl) -> float:
    """ISO 8980-1: the smaller the cylinder, the wider the axis may drift."""
    c = abs(float(cyl or 0))
    return 16 if c <= 0.25 else 9 if c <= 0.5 else 6 if c <= 0.75 else 4 if c <= 1.5 else 3


def target(session: Session, job: LabJob) -> dict:
    """What the glasses must measure: the order's lens lines, else its Rx."""
    out = {"od": {}, "os": {}, "pd": None}
    order = session.get(SalesOrder, job.order_id) if job.order_id else None
    if order is not None:
        for ln in session.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)
                                  .order_by(SalesOrderLine.id)).scalars():
            if ln.rx_sph is None and ln.rx_cyl is None:
                continue
            vals = {"sph": ln.rx_sph, "cyl": ln.rx_cyl, "axis": ln.rx_axis, "add": ln.rx_add}
            for eye in (("od", "os") if ln.rx_eye in ("ou", "") else (ln.rx_eye,)):
                if eye in out and not out[eye]:
                    out[eye] = vals
            if ln.rx_pd and out["pd"] is None:
                try:
                    out["pd"] = float(str(ln.rx_pd).split("/")[0])
                except ValueError:
                    pass
    rx = session.get(Prescription, job.prescription_id) if job.prescription_id else None
    if rx is not None:
        if not out["od"]:
            out["od"] = {"sph": rx.right_sphere, "cyl": rx.right_cylinder, "axis": rx.right_axis, "add": rx.right_add}
        if not out["os"]:
            out["os"] = {"sph": rx.left_sphere, "cyl": rx.left_cylinder, "axis": rx.left_axis, "add": rx.left_add}
        if out["pd"] is None:
            out["pd"] = rx.pd
    return out


def variances(want: dict, got: dict) -> list[str]:
    """Readings outside tolerance, in words."""
    bad = []
    for eye, name in (("od", "Right"), ("os", "Left")):
        w, g = want.get(eye) or {}, got.get(eye) or {}
        for k, tol in (("sph", TOL_POWER), ("cyl", TOL_POWER), ("add", TOL_ADD)):
            if w.get(k) is None and g.get(k) in (None, 0):
                continue
            a, b = float(w.get(k) or 0), g.get(k)
            if b is None:
                bad.append(f"{name} {k.upper()} not measured")
            elif abs(float(b) - a) > tol:
                bad.append(f"{name} {k.upper()} {float(b):+.2f}, ordered {a:+.2f}")
        if w.get("cyl") not in (None, 0) and w.get("axis") is not None:
            b = g.get("axis")
            if b is None:
                bad.append(f"{name} AXIS not measured")
            else:
                d = abs(float(b) - float(w["axis"])) % 180
                d = min(d, 180 - d)
                if d > axis_tolerance(w["cyl"]):
                    bad.append(f"{name} AXIS {float(b):g}°, ordered {float(w['axis']):g}°")
    if want.get("pd") and got.get("pd") is not None and abs(float(got["pd"]) - float(want["pd"])) > TOL_PD:
        bad.append(f"PD {float(got['pd']):g}, ordered {float(want['pd']):g}")
    return bad


def outward_state(session: Session, job: LabJob) -> str:
    qc = _latest(session, stage="outward", lab_job_id=job.id)
    return "" if qc is None else ("passed" if qc.passed else "failed")


def outward(session: Session, job: LabJob, *, measured: dict, ticks, passed: bool, reason: str = "",
            remake: str = "lenses", wasted: bool = False, user_id: int | None = None) -> QualityCheck:
    """The finished glasses on the lensometer and by eye, before they leave."""
    if job.status != "fitted":
        raise ValueError("the glasses are checked once the lab has fitted them")
    ticks = set(ticks or ())
    reason = " ".join(str(reason or "").split())[:300]
    want = target(session, job)
    bad = variances(want, measured)
    if passed:
        from .supply import return_pending
        coming = return_pending(session, job.order_id)
        if coming is not None:
            raise ValueError(f"the glasses are still on their way back from the shop ({coming.code}); "
                             "mark them arrived first")
        if bad:
            raise ValueError("out of tolerance, so it cannot pass: " + "; ".join(bad))
        if _ticks_missing(ticks, OUTWARD_CHECKS):
            raise ValueError("tick every check to pass the glasses, or fail them: "
                             + ", ".join(_ticks_missing(ticks, OUTWARD_CHECKS)).lower())
    elif not reason and not bad:
        raise ValueError("say what is wrong with the glasses")
    if not passed and remake not in REMAKE:
        raise ValueError("pick whether the lenses are remade or re-edged")
    order = session.get(SalesOrder, job.order_id) if job.order_id else None
    with txn() as t:
        qc = _save(session, QualityCheck(
            stage="outward", order_id=job.order_id, lab_job_id=job.id, passed=bool(passed),
            checklist_json=json.dumps(sorted(ticks)),
            measured_rx_json=json.dumps({"measured": measured, "ordered": want, "out_of_tolerance": bad}),
            failure_reason=reason or "; ".join(bad), checked_by=user_id), t)
    if passed:
        if job.lab_shop_id and order is not None and job.lab_shop_id != order.shop_id:
            from .stock_requests import dispatch_order
            dispatch_order(session, order, user_id)
        else:
            _ready(session, job, order, t=None)
        return qc
    # Branch E: back to the lab
    with txn() as t:
        job.remake_count = (job.remake_count or 0) + 1
        job.status = "ordered" if remake == "lenses" else "edged"
        job.ready_at = None
        job.notes = (f"Remake {job.remake_count}: {qc.failure_reason}"[:120] + " · " + (job.notes or ""))[:200]
        capture(session, job, "update", t)
        set_stage(session, order, "sent_to_lab", t, back=True)
    if wasted and remake == "lenses" and order is not None:
        _waste_lenses(session, job, order, user_id)
    return qc


def _waste_lenses(session: Session, job: LabJob, order: SalesOrder, user_id: int | None) -> None:
    """Lenses spoilt in the lab are written off at the lab and asked for again."""
    from . import damages
    from .reservations import _set
    from .stock_requests import create_request, draft_po
    from ..models import StockReservation
    where = job.lab_shop_id or order.shop_id
    again = []
    for res in session.execute(select(StockReservation).where(
            StockReservation.order_id == order.id, StockReservation.shop_id == where,
            StockReservation.status == "active")).scalars().all():
        p = session.get(Product, res.product_id)
        if not p or p.kind not in ("lens", "contact_lens") or res.qty <= 0:
            continue
        qty = res.qty
        damages.record(session, product_id=p.id, qty=qty, shop_id=where, user_id=user_id, reason="broken",
                       note=f"Spoilt in the lab, job {job.number} (order {order.number})")
        with txn() as t:
            _set(session, session.get(SalesOrderLine, res.so_line_id), order.id, where, 0, t)
        again.append({"product_id": p.id, "qty": qty, "so_line_id": res.so_line_id})
    if again:
        req = create_request(session, shop_id=order.shop_id, lines=again, user_id=user_id, order_id=order.id,
                             note=f"New lenses: remake of job {job.number}")
        draft_po(session, req, user_id)
        set_stage(session, order, "submitted_to_ho", back=True)


def _ready(session: Session, job: LabJob, order: SalesOrder | None, t) -> None:
    from .orders import set_lab_status
    set_lab_status(session, job, "ready")
    if order is not None:
        set_stage(session, order, "ready_for_pickup", t)
        tell_customer(session, order)


# ------------------------------------------------------------ 3. at the shop
def parcels(session: Session, order: SalesOrder) -> list[Transfer]:
    """Goods of this order on their way to its shop."""
    return list(session.execute(select(Transfer).where(
        Transfer.order_id == order.id, Transfer.to_shop == order.shop_id,
        Transfer.status == "in_transit").order_by(Transfer.id)).scalars())


def receive_parcel(session: Session, order: SalesOrder, *, intact: bool, reason: str = "",
                   user_id: int | None = None) -> QualityCheck:
    """The shop opens the parcel from head office."""
    from .orders import order_lab_job
    from .reservations import move
    from .stock_requests import head_office_shop, receive_transfer
    from ..models import TransferLine
    trs = parcels(session, order)
    if not trs:
        raise ValueError("no parcel is on its way to this shop for the order")
    reason = " ".join(str(reason or "").split())[:300]
    if not intact and not reason:
        raise ValueError("say what is damaged")
    job = order_lab_job(session, order.id)
    if intact:
        for tr in trs:
            receive_transfer(session, tr, user_id=user_id)
        with txn() as t:
            qc = _save(session, QualityCheck(stage="branch_transit", order_id=order.id, passed=True,
                                             transfer_id=trs[-1].id, lab_job_id=job.id if job else None,
                                             checked_by=user_id), t)
        if order.is_customer_own_frame and job is not None and not job.lab_shop_id \
                and job.status in ("ordered", "surfaced", "edged", "fitted"):
            # the lenses reached the shop: its lab fits them into the customer's frame
            set_stage(session, order, "sent_to_lab", back=True)
            return qc
        if job and job.status not in ("ready", "delivered", "cancelled"):
            from .orders import set_lab_status
            set_lab_status(session, job, "ready")
        set_stage(session, order, "ready_for_pickup")
        tell_customer(session, order)
        return qc
    # Branch F: damaged on the way. The goods never reached the shop's books:
    # they go back to head office, which fixes or remakes them.
    ho = head_office_shop(session)
    with txn() as t:
        qc = _save(session, QualityCheck(stage="branch_transit", order_id=order.id, passed=False,
                                         transfer_id=trs[-1].id, lab_job_id=job.id if job else None,
                                         failure_reason=reason, checked_by=user_id), t)
        from .supply import cancelled, shipment_of
        for tr in trs:
            tr.status, tr.received_at = "cancelled", datetime.utcnow()
            capture(session, tr, "update", t)
            cancelled(session, shipment_of(session, "transfer", tr.id),
                      f"Arrived damaged ({reason}); going back to head office to be fixed or remade", t)
            for tl in session.execute(select(TransferLine).where(TransferLine.transfer_id == tr.id)).scalars():
                move(session, order.id, tl.product_id, tr.to_shop, tr.from_shop, tl.qty, t)
            for req in session.execute(select(StockRequest).where(StockRequest.transfer_id == tr.id,
                                                                  StockRequest.status == "sent")).scalars():
                req.status, req.transfer_id = "at_ho", None
                capture(session, req, "update", t)
        if job and job.status != "cancelled":
            job.remake_count = (job.remake_count or 0) + 1
            job.status = "fitted"
            job.notes = (f"Damaged on the way: {reason}"[:120] + " · " + (job.notes or ""))[:200]
            capture(session, job, "update", t)
            set_stage(session, order, "outward_qc", t, back=True)
        else:
            set_stage(session, order, "inward_qc", t, back=True)
    from .supply import add_problem, shipment_of as _ship_of, start_return
    shop = session.get(Shop, order.shop_id)
    back = start_return(session, order, shop_name=shop.name if shop else "the shop", ho_name=ho.name)
    value = 0.0
    for tr in trs:
        for tl in session.execute(select(TransferLine).where(TransferLine.transfer_id == tr.id)).scalars():
            p = session.get(Product, tl.product_id)
            value += float(tl.qty) * float(p.cost or 0) if p else 0.0
    add_problem(session, kind="damaged", shop_id=order.shop_id, from_shop=ho.id,
                shipment=_ship_of(session, "transfer", trs[-1].id), transfer_id=trs[-1].id, order_id=order.id,
                value=value, note=f"Glasses for {order.number}: {reason}", user_id=user_id)
    notices.post(session, shop_id=ho.id, kind="transit_damage", user_id=user_id,
                 title=f"Damaged on the way: {order.number}",
                 body=f"The parcel for {order.number} reached the shop damaged: {reason}. "
                      f"The shop sends the glasses back on {back.code}; check or remake them when they arrive.",
                 link="/head-office#chase")
    return qc


def message_text(session: Session, order: SalesOrder) -> str:
    shop = session.get(Shop, order.shop_id)
    cust = session.get(Customer, order.customer_id) if order.customer_id else None
    return (f"Hello {cust.name if cust else ''}, your glasses for order {order.number} are ready "
            f"for pickup at {shop.name if shop else 'our shop'}. Thank you!").replace("Hello ,", "Hello,")


def whatsapp_link(session: Session, order: SalesOrder) -> str:
    from urllib.parse import quote
    cust = session.get(Customer, order.customer_id) if order.customer_id else None
    digits = "".join(ch for ch in (cust.phone if cust else "") or "" if ch.isdigit())
    if len(digits) < 7:
        return ""
    if len(digits) == 10:
        digits = "91" + digits
    return f"https://wa.me/{digits}?text={quote(message_text(session, order))}"


def tell_customer(session: Session, order: SalesOrder) -> MessageLog | None:
    """Queue the 'ready for pickup' message on the customer's own channel
    (WhatsApp or SMS). A gateway set in config sends it; the shop can also
    send it with one click from the order."""
    cust = session.get(Customer, order.customer_id) if order.customer_id else None
    if cust is None or not (cust.phone or "").strip():
        return None
    channel = cust.preferred_channel if cust.preferred_channel in ("sms", "whatsapp") else "whatsapp"
    msg = MessageLog(customer_id=cust.id, template_code="order_ready", channel=channel,
                     body=message_text(session, order), status="queued", shop_id=order.shop_id)
    with txn() as t:
        session.add(msg)
        session.flush()
        capture(session, msg, "insert", t)
    _gateway(session, msg, cust)
    return msg


def _gateway(session: Session, msg: MessageLog, cust: Customer) -> None:
    """POST the message to the gateway in config.yaml (messaging.webhook_url),
    when one is set. Without one the message stays queued for the shop."""
    try:
        from .. import config
        url = ((config.load_config() or {}).get("messaging") or {}).get("webhook_url")
    except Exception:
        url = None
    if not url:
        return
    import urllib.request
    body = json.dumps({"to": cust.phone, "channel": msg.channel, "text": msg.body}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}),
                               timeout=5)
        status = "sent"
    except Exception:
        status = "failed"
    with txn() as t:
        msg.status = status
        capture(session, msg, "update", t)


def history(session: Session, order_id: int) -> list[QualityCheck]:
    return list(session.execute(select(QualityCheck).where(QualityCheck.order_id == order_id)
                                .order_by(QualityCheck.id)).scalars())
