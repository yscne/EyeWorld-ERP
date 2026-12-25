"""Head office supply: shops ask the head office for stock.

The head office is a warehouse (the shop marked is_head_office) run by the
head office person (role ``head_office``, not tied to a shop). It holds stock
but never sells: no till sale, sales order, quotation or patient visit is
made there. A shop raises a stock request, by hand or automatically for the
lines of a sales order it cannot fill from its own shelf. Head office
  - sends it from another shop's stock (or its own): a Transfer to the asking
    shop, which the shop receives when the goods arrive;
  - orders it from a supplier, one request or several together on one
    purchase order delivered to the head office warehouse. The goods arrive
    there (request "at_ho"), are checked, go to the lab when they are made
    into glasses, and are then dispatched to the shop on a Transfer;
  - or rejects it with a reply.
Either way the request is done when the asking shop receives the goods.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import (POLine, Product, PurchaseOrder, SalesOrder, SalesOrderLine, Shop,
                      StockMove, StockRequest, StockRequestLine, Supplier, Transfer,
                      TransferLine)
from . import shop_supply
from .common import next_number, stock_map
from .numbering import next_reference
from .sync_capture import capture, txn

OPEN = ("pending",)                       # waiting for the head office
ACTIVE = ("pending", "sent", "ordered", "at_ho")   # not finished yet
# "ordering" is a status from the first version (a label with no purchase order)
STATUS_LABEL = {"pending": "Waiting for head office", "ordering": "Head office is ordering it",
                "ordered": "Ordered from supplier", "at_ho": "At head office",
                "sent": "Sent — on the way",
                "received": "Received", "rejected": "Rejected", "cancelled": "Cancelled"}


# ------------------------------------------------------------- who is who
def is_head_office_user(user) -> bool:
    """The head office: may move stock between shops and is not tied to one."""
    from .. import auth
    return bool(user) and not user.shop_id and auth.has_perm(user, "transfers")


def head_office_shop(session: Session) -> Shop:
    """The head office warehouse, made the first time it is needed."""
    shop = session.execute(select(Shop).where(Shop.is_head_office == True)  # noqa: E712
                           .order_by(Shop.active.desc(), Shop.id)).scalars().first()
    if shop is not None:
        if not shop.active:
            with txn() as t:
                shop.active = True
                capture(session, shop, "update", t)
        return shop
    # an earlier version unmarked its head office shop: it becomes the warehouse again
    old = session.execute(select(Shop).where(Shop.code == "HO").order_by(Shop.id)).scalars().first()
    if old is not None:
        with txn() as t:
            old.is_head_office, old.active = True, True
            capture(session, old, "update", t)
        return old
    taken = set(session.execute(select(Shop.code)).scalars())
    code = next(c for c in ("HO", "HO1", "HO2", "HQ", "HOFF") if c not in taken)
    shop = Shop(code=code, name="Head Office", is_head_office=True, active=True, order_prefix="HO")
    with txn() as t:
        session.add(shop)
        session.flush()
        capture(session, shop, "insert", t)
    return shop


def ensure_head_office(session: Session) -> bool:
    """At start: there is a head office warehouse. True when one was made."""
    before = session.execute(select(func.count(Shop.id)).where(
        Shop.is_head_office == True, Shop.active == True)).scalar()  # noqa: E712
    head_office_shop(session)
    return not before


def is_ho_shop(session: Session, shop_id: int | None) -> bool:
    shop = session.get(Shop, shop_id) if shop_id else None
    return bool(shop and shop.is_head_office)


# --------------------------------------------------------- what can be sent
def in_transit_out(session: Session, shop_id: int | None = None) -> dict:
    """Qty on transfers that have left a shop but are not received yet. Stock
    leaves the sending shop's books only on receipt, so this is already
    promised and must not be sent or moved a second time.
    Keyed by product id, or by (shop id, product id) when shop_id is None."""
    stmt = (select(Transfer.from_shop, TransferLine.product_id, func.sum(TransferLine.qty))
            .join(Transfer, Transfer.id == TransferLine.transfer_id)
            .where(Transfer.status == "in_transit")
            .group_by(Transfer.from_shop, TransferLine.product_id))
    if shop_id is not None:
        stmt = stmt.where(Transfer.from_shop == shop_id)
    out = {}
    for sid, pid, qty in session.execute(stmt):
        out[pid if shop_id is not None else (sid, pid)] = float(qty or 0.0)
    return out


def available_map(session: Session, shop_id: int, for_order: int | None = None) -> dict[int, float]:
    """On hand at a shop minus what is already on its way out of it and what
    is held for sales orders (except for_order's own holds)."""
    from .reservations import held
    from .supply import waiting
    have = stock_map(session, shop_id=shop_id)
    for pid, q in in_transit_out(session, shop_id).items():
        have[pid] = have.get(pid, 0.0) - q
    for pid, q in held(session, shop_id, except_order=for_order).items():
        have[pid] = have.get(pid, 0.0) - q
    # head office: goods not checked yet, and goods bought for a shop's request
    for pid, q in waiting(session, shop_id).items():
        have[pid] = have.get(pid, 0.0) - q
    for pid, q in session.execute(
            select(StockRequestLine.product_id, func.sum(StockRequestLine.qty))
            .join(StockRequest, StockRequest.id == StockRequestLine.request_id)
            .where(StockRequest.status == "at_ho", StockRequest.order_id.is_(None))
            .group_by(StockRequestLine.product_id)).all() if is_ho_shop(session, shop_id) else ():
        have[pid] = have.get(pid, 0.0) - float(q or 0.0)
    # part of a shop's order arrived and waits for the rest: it is still theirs
    for pid, q in session.execute(
            select(POLine.product_id, func.sum(POLine.received_qty))
            .join(PurchaseOrder, PurchaseOrder.id == POLine.po_id)
            .join(StockRequestLine, StockRequestLine.id == POLine.request_line_id)
            .join(StockRequest, StockRequest.id == StockRequestLine.request_id)
            .where(PurchaseOrder.shop_id == shop_id, StockRequest.status == "ordered")
            .group_by(POLine.product_id)).all():
        have[pid] = have.get(pid, 0.0) - float(q or 0.0)
    return have


# ---------------------------------------------------------------- requests
def lines_of(session: Session, req_id: int) -> list[StockRequestLine]:
    return list(session.execute(select(StockRequestLine).where(
        StockRequestLine.request_id == req_id).order_by(StockRequestLine.id)).scalars())


def track(session: Session, code: str, shop_id: int | None) -> tuple[list[StockRequest], list[PurchaseOrder]]:
    """What a branch asks about: a head office reference, or the number of the
    request, sales order or purchase order. Purchases without a request are
    the second list. shop_id: only that shop's."""
    code = " ".join(str(code or "").split()).upper()
    if not code:
        return [], []
    orders = select(SalesOrder.id).where(func.upper(SalesOrder.number) == code)
    pos = select(PurchaseOrder.id).where(func.upper(PurchaseOrder.number) == code)
    reqs = select(StockRequest).where(or_(func.upper(StockRequest.ref_no) == code, func.upper(StockRequest.number) == code,
                                          StockRequest.order_id.in_(orders), StockRequest.po_id.in_(pos)))
    direct = select(PurchaseOrder).where(
        or_(func.upper(PurchaseOrder.ref_no) == code, PurchaseOrder.id.in_(pos), PurchaseOrder.sales_order_id.in_(orders)),
        PurchaseOrder.status != "draft",
        PurchaseOrder.id.not_in(select(StockRequest.po_id).where(StockRequest.po_id.is_not(None))))
    if shop_id:
        reqs, direct = reqs.where(StockRequest.shop_id == shop_id), direct.where(PurchaseOrder.shop_id == shop_id)
    return (list(session.execute(reqs.order_by(StockRequest.id.desc()).limit(20)).scalars()),
            list(session.execute(direct.order_by(PurchaseOrder.id.desc()).limit(20)).scalars()))


def for_order(session: Session, order_id: int) -> list[StockRequest]:
    return list(session.execute(select(StockRequest).where(StockRequest.order_id == order_id)
                                .order_by(StockRequest.id)).scalars())


def lens_text(so_line: SalesOrderLine | None) -> str:
    """The powers the lens must be made to, from the sales order line."""
    if not so_line:
        return ""
    from .common import eye_label
    eye = eye_label(so_line.rx_eye)
    bits = []
    for label, val, fmt in (("SPH", so_line.rx_sph, "{:+.2f}"), ("CYL", so_line.rx_cyl, "{:+.2f}"),
                            ("Axis", so_line.rx_axis, "{:g}"), ("Add", so_line.rx_add, "{:+.2f}")):
        if val is not None:
            bits.append(f"{label} {fmt.format(val)}")
    from .special_orders import summary
    if so_line.rx_pd and not so_line.special_details:
        bits.append("PD " + so_line.rx_pd)
    if so_line.special_details:
        bits.append(summary(so_line.special_details))
    if not bits:
        return ""
    return (eye + ": " if eye else "") + " · ".join(bits)


def create_request(session: Session, *, shop_id: int, lines: list[dict], user_id: int | None,
                   order_id: int | None = None, from_shop: int | None = None,
                   note: str = "") -> StockRequest:
    """lines: [{product_id, qty, so_line_id?}]. from_shop: a shop the asking shop
    would like it from (the head office can still send it from elsewhere)."""
    shop = session.get(Shop, shop_id)
    if not shop or not shop.active:
        raise ValueError("pick the shop that needs the stock")
    if from_shop and (from_shop == shop_id or not session.get(Shop, from_shop)):
        raise ValueError("pick a different shop to get the stock from")
    clean = []
    for ln in lines:
        try:
            pid, qty = int(ln.get("product_id") or 0), float(ln.get("qty") or 0)
        except (TypeError, ValueError):
            raise ValueError("every line needs a product and a quantity")
        p = session.get(Product, pid) if pid else None
        if not p or qty <= 0:
            raise ValueError("every line needs a product and a quantity above 0")
        if p.kind == "service":
            raise ValueError(f"{p.name} is a service — there is no stock to send")
        clean.append((pid, qty, ln.get("so_line_id")))
    if not clean:
        raise ValueError("add at least one product to the request")
    req = StockRequest(number=next_number(session, StockRequest, "REQ"), shop_id=shop_id,
                       from_shop=from_shop or None, order_id=order_id,
                       note=str(note or "").strip()[:300], created_by=user_id)
    with txn() as t:
        session.add(req)
        session.flush()
        capture(session, req, "insert", t)
        from .barcodes import lens_codes_for_request_line
        for pid, qty, so_line in clean:
            ln = StockRequestLine(request_id=req.id, product_id=pid, qty=qty,
                                  so_line_id=int(so_line) if so_line else None)
            session.add(ln)
            session.flush()
            capture(session, ln, "insert", t)
            # a custom lens gets its barcode now, with the order
            lens_codes_for_request_line(session, ln, t)
    return req


def order_needs(session: Session, order: SalesOrder) -> list[dict]:
    """Lines of a sales order the shop cannot fill from its shelf and that no
    request still in hand already covers. Goods ordered from a supplier are on
    a purchase order, which short_lines already counts."""
    from .procurement import short_lines
    session.flush()
    asked: dict[int, float] = {}
    for req in for_order(session, order.id):
        if req.status in ("pending", "ordering", "sent", "at_ho"):
            for ln in lines_of(session, req.id):
                if ln.so_line_id:
                    asked[ln.so_line_id] = asked.get(ln.so_line_id, 0.0) + ln.qty
    out = []
    for s in short_lines(session, order):
        p = session.get(Product, s["product_id"])
        if not p or p.kind == "service":
            continue
        qty = s["to_buy"] - asked.get(s["line"].id, 0.0)
        if qty > 1e-6:
            out.append({"product_id": p.id, "qty": qty, "so_line_id": s["line"].id})
    return out


def request_for_order(session: Session, order: SalesOrder, user_id: int | None,
                      note: str = "") -> StockRequest | None:
    """Ask the head office for what the order's shop is short of (and the lines
    marked to be ordered), with a draft purchase order for head office to
    finish. None when nothing is needed."""
    if order.status in ("completed", "cancelled") or order.disc_state in ("pending", "rejected"):
        return None
    session.flush()   # the order's own lines may not be written yet
    needs = order_needs(session, order)
    from .barcodes import cancel_orphans
    if not needs:
        with txn() as t:
            cancel_orphans(session, order.id, t)
        return None
    req = create_request(session, shop_id=order.shop_id, lines=needs, user_id=user_id,
                         order_id=order.id, note=note or f"For sales order {order.number}")
    draft_po(session, req, user_id)
    with txn() as t:
        # an edit took these lenses off the order
        cancel_orphans(session, order.id, t)
    from .workflow import set_stage
    set_stage(session, order, "submitted_to_ho")
    return req


# ------------------------------------------------------------- draft POs
def draft_po(session: Session, req: StockRequest, user_id: int | None) -> PurchaseOrder | None:
    """The back orders of a sales order as a draft purchase order at head office:
    no supplier yet (supplier_id 0). Head office picks the supplier and sends it,
    or sends the stock from another shop instead (the draft is then cancelled)."""
    if not req.order_id or req.po_id:
        return None
    order = session.get(SalesOrder, req.order_id)
    lines = lines_of(session, req.id)
    if not order or not lines or not all(ln.so_line_id for ln in lines):
        return None
    from ..models import SOPurchaseLink
    from .procurement import last_cost
    from .purchasing import create_po

    def cost(pid):
        c = last_cost(session, pid)
        if c is None:
            p = session.get(Product, pid)
            c = float(p.cost or 0.0) if p else 0.0
        return c
    po = create_po(session, shop_id=head_office_shop(session).id, supplier_id=0, user_id=user_id or 0,
                   lines=[{"product_id": ln.product_id, "qty": ln.qty, "unit_cost": cost(ln.product_id),
                           "source_so_line_id": ln.so_line_id, "request_line_id": ln.id} for ln in lines],
                   note=f"Back order for {order.number} ({req.number})",
                   expected=order.expected_date, status="draft", sales_order_id=order.id)
    with txn() as t:
        link = SOPurchaseLink(sales_order_id=order.id, po_id=po.id, created_by=user_id,
                              note=f"Draft from {req.number}")
        session.add(link)
        session.flush()
        capture(session, link, "insert", t)
        req.po_id = po.id
        capture(session, req, "update", t)
    return po


def draft_of(session: Session, req: StockRequest) -> PurchaseOrder | None:
    po = session.get(PurchaseOrder, req.po_id) if req.po_id else None
    return po if po and po.status == "draft" else None


def _drop_draft(session: Session, req: StockRequest, t) -> None:
    """The request was answered another way (or withdrawn): its draft PO is void."""
    po = draft_of(session, req)
    if po:
        po.status = "cancelled"
        capture(session, po, "update", t)


def _no_lenses_bought(session: Session, req: StockRequest, t) -> None:
    """Nothing will be bought for this request: its custom lens codes stop counting."""
    from .barcodes import cancel_lens_codes
    cancel_lens_codes(session, request_line_ids=[ln.id for ln in lines_of(session, req.id)], t=t)


def _handled(req: StockRequest, user_id: int | None, reply: str) -> None:
    req.handled_by = user_id
    req.handled_at = datetime.utcnow()
    if reply:
        req.reply = str(reply).strip()[:300]


def _check_open(req: StockRequest) -> None:
    if req.status not in ("pending", "ordering"):
        raise ValueError("this request has already been dealt with")


def send(session: Session, req: StockRequest, *, from_shop: int, user_id: int | None,
         reply: str = "", courier: str = "", courier_ref: str = "") -> Transfer:
    """Send the request from another shop's stock: an in-transit transfer to
    the asking shop."""
    _check_open(req)
    src = session.get(Shop, from_shop)
    if not src or not src.active:
        raise ValueError("pick the shop to send it from")
    if src.id == req.shop_id:
        raise ValueError("the goods cannot be sent from the shop that asked for them")
    have = available_map(session, src.id)
    lines = lines_of(session, req.id)
    if src.is_head_office and req.status not in ("pending", "ordering"):
        raise ValueError("this request has already been dealt with")
    for ln in lines:
        if ln.qty > have.get(ln.product_id, 0.0) + 1e-6:
            p = session.get(Product, ln.product_id)
            raise ValueError(f"{src.name} has only {max(have.get(ln.product_id, 0.0), 0):g} of "
                             f"{p.name if p else ln.product_id} free to send — {ln.qty:g} needed")
        have[ln.product_id] = have.get(ln.product_id, 0.0) - ln.qty
    tr = Transfer(number=next_number(session, Transfer, "TRF"), from_shop=src.id,
                  to_shop=req.shop_id, created_by=user_id or 0, order_id=req.order_id,
                  note=f"Stock request {req.number}")
    with txn() as t:
        session.add(tr)
        session.flush()
        shop_supply.add_lines(session, tr, [(ln.product_id, ln.qty) for ln in lines])
        capture(session, tr, "insert", t)
        _drop_draft(session, req, t)
        _no_lenses_bought(session, req, t)
        req.status, req.transfer_id, req.from_shop = "sent", tr.id, src.id
        req.ref_no = next_reference(session, req.shop_id)
        _handled(req, user_id, reply)
        capture(session, req, "update", t)
        if req.order_id:
            from .workflow import set_stage
            set_stage(session, session.get(SalesOrder, req.order_id), "in_transit_to_branch", t)
    from . import notices
    from .supply import ship_transfer
    ship_transfer(session, tr, courier, courier_ref)
    notices.sent(session, req, src, user_id)
    return tr


def order_from_supplier(session: Session, req: StockRequest, *, supplier_id: int,
                        user_id: int | None, costs: dict | None = None,
                        expected: datetime | None = None, reply: str = "",
                        tracking: str = "") -> PurchaseOrder:
    """Buy one request in (see order_together)."""
    return order_together(session, [req], supplier_id=supplier_id, user_id=user_id, costs=costs,
                          expected=expected, reply=reply, tracking=tracking)


def order_together(session: Session, reqs: list[StockRequest], *, supplier_id: int,
                   user_id: int | None, costs: dict | None = None,
                   expected: datetime | None = None, reply: str = "",
                   tracking: str = "", prefix=None, details=None) -> PurchaseOrder:
    """Buy the requests of one or several shops in on ONE purchase order to
    one supplier, delivered to the head office warehouse. Each PO line points
    back at its request line (and the sales order line behind it). Their
    back-order drafts are withdrawn. costs: request line id -> cost each."""
    from ..models import SOPurchaseLink
    from .purchasing import create_po
    from .workflow import set_stage
    if not reqs:
        raise ValueError("tick the requests to order")
    for req in reqs:
        _check_open(req)
    sup = session.get(Supplier, supplier_id) if supplier_id else None
    if not sup:
        raise ValueError("pick the supplier to order from")
    costs = costs or {}

    def cost_of(ln):
        raw = costs.get(ln.id)
        if raw not in (None, ""):
            try:
                c = float(raw)
            except (TypeError, ValueError):
                raise ValueError("enter the cost as a number")
            if c < 0:
                raise ValueError("the cost cannot be below 0")
            return c
        p = session.get(Product, ln.product_id)
        return float(p.cost or 0.0) if p else 0.0

    rows = [(req, ln) for req in reqs for ln in lines_of(session, req.id)]
    if not rows:
        raise ValueError("these requests have no lines")
    from .special_orders import incomplete
    for req, ln in rows:
        so_line = session.get(SalesOrderLine, ln.so_line_id) if ln.so_line_id else None
        if so_line is not None and incomplete(so_line.special_details):
            order = session.get(SalesOrder, so_line.order_id)
            raise ValueError(f"{order.number if order else req.number}: the special order details of "
                             f"{so_line.description} are still to be filled on the sales order")
    ho = head_office_shop(session)
    orders = {req.order_id for req in reqs if req.order_id}
    draft = draft_of(session, reqs[0]) if len(reqs) == 1 else None
    if draft is not None:
        # one request with its back-order draft: the draft becomes the PO
        with txn() as t:
            total = 0.0
            for pl in session.execute(select(POLine).where(POLine.po_id == draft.id)).scalars():
                ln = next((l for _, l in rows if l.id == pl.request_line_id), None)
                if ln is not None:
                    pl.unit_cost = cost_of(ln)
                total += pl.qty * pl.unit_cost
            draft.supplier_id, draft.shop_id, draft.total = sup.id, ho.id, round(total, 2)
            draft.expected_date = expected
            capture(session, draft, "update", t)
            # a draft made on a shop computer has no lens codes yet: head office gives them now
            from .barcodes import lens_codes_for_po_line
            for pl in session.execute(select(POLine).where(POLine.po_id == draft.id)).scalars():
                lens_codes_for_po_line(session, pl, t)
        po = draft
    else:
        po = create_po(session, shop_id=ho.id, supplier_id=sup.id, user_id=user_id or 0,
                   prefix=prefix, lines=[{**(details or {}).get(ln.id, {}),
                           "product_id": ln.product_id, "qty": ln.qty, "unit_cost": cost_of(ln),
                           "source_so_line_id": ln.so_line_id, "request_line_id": ln.id}
                          for _, ln in rows],
                   note=("Stock requests " if len(reqs) > 1 else "Stock request ")
                   + ", ".join(r.number for r in reqs),
                   expected=expected, sales_order_id=next(iter(orders)) if len(orders) == 1 else None,
                   status="draft")
    po.supplier_id = sup.id
    with txn() as t:
        # each shop follows its own reference; a PO for one shop carries it too
        for req in reqs:
            if not req.ref_no:
                req.ref_no = next_reference(session, req.shop_id)
        shops = {req.shop_id for req in reqs}
        po.status = "submitted"
        po.ref_no = reqs[0].ref_no if len(shops) == 1 and len({r.ref_no for r in reqs}) == 1 \
            else next_reference(session, ho.id)
        po.tracking_no = str(tracking or "").strip()[:80]
        po.sent_at = datetime.utcnow()
        capture(session, po, "update", t)
        for oid in sorted(orders):
            link = SOPurchaseLink(sales_order_id=oid, po_id=po.id, created_by=user_id,
                                  note="Head office order " + po.number)
            session.add(link)
            session.flush()
            capture(session, link, "insert", t)
        for req in reqs:
            if draft is None:
                _drop_draft(session, req, t)
            req.status, req.po_id = "ordered", po.id
            _handled(req, user_id, reply)
            capture(session, req, "update", t)
            if req.order_id:
                set_stage(session, session.get(SalesOrder, req.order_id), "sourcing", t)
    from . import notices
    for req in reqs:
        notices.po_sent(session, po, req, user_id)
    return po


def requests_of_po(session: Session, po: PurchaseOrder) -> list[StockRequest]:
    return list(session.execute(select(StockRequest).where(StockRequest.po_id == po.id)
                                .order_by(StockRequest.id)).scalars())


def update_tracking(session: Session, po: PurchaseOrder, *, expected: datetime | None,
                    tracking: str, user_id: int | None) -> None:
    """Head office changes a sent PO's expected date or tracking number; the
    shop is told each time."""
    if po.status not in ("submitted", "partial"):
        raise ValueError("only a purchase order still on the way can be updated")
    tracking = str(tracking or "").strip()[:80]
    if expected == po.expected_date and tracking == (po.tracking_no or ""):
        return
    with txn() as t:
        po.expected_date, po.tracking_no = expected, tracking
        capture(session, po, "update", t)
    from . import notices
    for req in requests_of_po(session, po) or [None]:
        notices.po_sent(session, po, req, user_id, update=True)


def reject(session: Session, req: StockRequest, *, user_id: int | None, reply: str) -> None:
    from .workflow import set_stage
    _check_open(req)
    if not str(reply or "").strip():
        raise ValueError("say why the request is rejected, so the shop knows")
    order = session.get(SalesOrder, req.order_id) if req.order_id else None
    with txn() as t:
        _drop_draft(session, req, t)
        _no_lenses_bought(session, req, t)
        req.status = "rejected"
        _handled(req, user_id, reply)
        capture(session, req, "update", t)
        # the order is back with the shop: change the product, or cancel it
        set_stage(session, order, "draft", t, back=True)
    from . import notices
    notices.post(session, shop_id=req.shop_id, kind="warning", user_id=user_id,
                 title=f"Head office cannot supply {req.number}" + (f" for order {order.number}" if order else ""),
                 body=str(reply).strip()[:300], link=f"/orders/{order.id}" if order else "/stock-requests")


def supplier_cannot(session: Session, req: StockRequest, *, user_id: int | None, reply: str) -> None:
    """The supplier cannot supply what head office ordered for this request.
    What is still due for it comes off the purchase order (the order is
    cancelled once nothing is left on it) and the request goes back to head
    office, to buy elsewhere, send from a shop, or refuse."""
    from .workflow import set_stage
    if req.status != "ordered" or not req.po_id:
        raise ValueError("this request is not waiting on a supplier")
    po = session.get(PurchaseOrder, req.po_id)
    if po is None or po.status not in ("submitted", "partial"):
        raise ValueError("this purchase order is no longer open")
    if not str(reply or "").strip():
        raise ValueError("say what the supplier said, so the shop knows")
    mine = {ln.id for ln in lines_of(session, req.id)}
    pls = list(session.execute(select(POLine).where(POLine.po_id == po.id)).scalars())
    if any(pl.request_line_id in mine and float(pl.received_qty or 0) > 1e-9 for pl in pls):
        raise ValueError("part of this has already arrived: receive what came, and ask the shop to "
                         "order the rest again")
    order = session.get(SalesOrder, req.order_id) if req.order_id else None
    with txn() as t:
        total = 0.0
        for pl in pls:
            if pl.request_line_id in mine:
                pl.qty = float(pl.received_qty or 0.0)
                capture(session, pl, "update", t)
            total += float(pl.qty or 0.0) * float(pl.unit_cost or 0.0)
        po.total = round(total, 2)
        if all(float(pl.qty or 0) <= 1e-9 for pl in pls):
            po.status = "cancelled"
        elif all(float(pl.received_qty or 0) >= float(pl.qty or 0) - 1e-9 for pl in pls):
            po.status = "received"
        po.note = ((po.note or "") + f" | {req.number} taken off: {str(reply).strip()[:150]}").strip(" |")[:500]
        capture(session, po, "update", t)
        req.status, req.po_id = "pending", None
        _handled(req, user_id, "Supplier could not supply: " + str(reply).strip())
        capture(session, req, "update", t)
        set_stage(session, order, "submitted_to_ho", t, back=True)
    from . import notices
    notices.post(session, shop_id=req.shop_id, kind="warning", user_id=user_id,
                 title=f"Supplier cannot supply {req.number}" + (f" (order {order.number})" if order else ""),
                 body=f"{str(reply).strip()[:200]}. Head office is finding it elsewhere.",
                 link=f"/orders/{order.id}" if order else "/stock-requests")
    po_received(session, po)


def cancel(session: Session, req: StockRequest, *, user_id: int | None) -> None:
    """The asking shop withdraws a request the head office has not acted on."""
    if req.status not in ("pending", "ordering"):
        raise ValueError("only a request the head office has not acted on can be cancelled")
    with txn() as t:
        _drop_draft(session, req, t)
        _no_lenses_bought(session, req, t)
        req.status = "cancelled"
        req.handled_by, req.handled_at = user_id, datetime.utcnow()
        capture(session, req, "update", t)


# ------------------------------------------------------------------ arrival
def receive_transfer(session: Session, tr: Transfer, by: str = "", user_id: int | None = None) -> None:
    """The goods of a transfer arrived: they leave the sending shop and enter
    the receiving one. Raises ValueError when the sender no longer has them."""
    if tr.status != "in_transit":
        raise ValueError("this transfer is not on the way")
    lines = session.execute(select(TransferLine).where(TransferLine.transfer_id == tr.id)).scalars().all()
    src_qty = stock_map(session, shop_id=tr.from_shop)
    for ln in lines:
        have = src_qty.get(ln.product_id, 0.0)
        if ln.qty > have + 1e-6:
            p = session.get(Product, ln.product_id)
            raise ValueError(f"the sending shop no longer has {ln.qty:g} of "
                             f"{p.name if p else ln.product_id} — ask the head office")
        src_qty[ln.product_id] = have - ln.qty
    with txn() as t:
        for ln in lines:
            session.add(StockMove(product_id=ln.product_id, shop_id=tr.from_shop, qty=-ln.qty,
                                  unit_cost=ln.unit_cost, reason="transfer_out",
                                  ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
            session.add(StockMove(product_id=ln.product_id, shop_id=tr.to_shop, qty=ln.qty,
                                  unit_cost=ln.unit_cost, reason="transfer_in",
                                  ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
        tr.status = "received"
        tr.received_at = datetime.utcnow()
        capture(session, tr, "update", t)
        from .supply import received, shipment_of
        dst = session.get(Shop, tr.to_shop)
        received(session, shipment_of(session, "transfer", tr.id), by=by or (dst.name if dst else ""), t=t)
        shop_supply.on_received(session, tr, user_id)      # from head office: the shop has bought it
        transfer_received(session, tr, t)


def receive_po(session: Session, po: PurchaseOrder, user_id: int | None = None):
    """Everything still due on a purchase order arrived at its shop."""
    from .purchasing import receive_grn
    due: dict[int, list] = {}
    for pl in session.execute(select(POLine).where(POLine.po_id == po.id).order_by(POLine.id)).scalars():
        left = max(float(pl.qty or 0.0) - float(pl.received_qty or 0.0), 0.0)
        if left > 1e-9:
            row = due.setdefault(pl.product_id, [0.0, 0.0])
            row[0] += left
            row[1] += left * float(pl.unit_cost or 0.0)
    if not due:
        raise ValueError("everything on this purchase order has already arrived")
    grn = receive_grn(session, po_id=po.id, supplier_id=po.supplier_id, shop_id=po.shop_id,
                      lines=[{"product_id": pid, "qty": q, "unit_cost": round(v / q, 4)}
                             for pid, (q, v) in due.items()],
                      note="Received at head office" if is_ho_shop(session, po.shop_id) else "Received at the shop")
    po_received(session, po)
    return grn


def receive(session: Session, req: StockRequest, user_id: int | None = None) -> None:
    """The asking shop confirms the goods of its request arrived."""
    if req.status == "sent" and req.transfer_id:
        tr = session.get(Transfer, req.transfer_id)
        if not tr:
            raise ValueError("the transfer for this request is gone")
        order = session.get(SalesOrder, tr.order_id) if tr.order_id else None
        if order is not None and tr.to_shop == order.shop_id and is_ho_shop(session, tr.from_shop):
            # an order's parcel from head office: received as checked and intact
            from .quality import receive_parcel
            receive_parcel(session, order, intact=True, user_id=user_id)
            return
        receive_transfer(session, tr, user_id=user_id)
    elif req.status == "ordered" and req.po_id:
        po = session.get(PurchaseOrder, req.po_id)
        if not po:
            raise ValueError("the purchase order for this request is gone")
        if po.shop_id != req.shop_id:
            raise ValueError("these goods come to head office first; head office sends them on to the shop")
        receive_po(session, po, user_id)
    else:
        raise ValueError("nothing is on the way for this request")


def transfer_received(session: Session, transfer: Transfer, t=None) -> None:
    """Called when a transfer arrives: the requests it was sent for are done,
    and an order's goods are held for it at the shop they reached."""
    rows = session.execute(select(StockRequest).where(
        StockRequest.transfer_id == transfer.id, StockRequest.status == "sent")).scalars().all()
    for req in rows:
        req.status = "received"
        if t is not None:
            capture(session, req, "update", t)
    order_ids = {r.order_id for r in rows if r.order_id} | ({transfer.order_id} if transfer.order_id else set())
    if order_ids:
        from .reservations import sync_shop
        session.flush()
        for oid in order_ids:
            order = session.get(SalesOrder, oid)
            if order and order.shop_id == transfer.to_shop:
                sync_shop(session, order, t)
                arrived(session, order, t)
            elif order and is_ho_shop(session, transfer.to_shop):
                # the shop's frame reached head office for fitting
                from .quality import to_lab_when_ready
                to_lab_when_ready(session, order)


def po_received(session: Session, po: PurchaseOrder) -> None:
    """Called after goods arrive on a purchase order: once all of it is in,
    the requests it was ordered for are done."""
    session.flush()
    if po.status not in ("received", "closed"):
        return
    rows = session.execute(select(StockRequest).where(
        StockRequest.po_id == po.id, StockRequest.status == "ordered")).scalars().all()
    if not rows:
        return
    at_ho = is_ho_shop(session, po.shop_id)
    from .reservations import hold_at, sync_shop
    from .workflow import set_stage
    with txn() as t:
        for req in rows:
            # at head office the goods wait for their check; else they reached the shop
            req.status = "at_ho" if at_ho and req.shop_id != po.shop_id else "received"
            capture(session, req, "update", t)
            order = session.get(SalesOrder, req.order_id) if req.order_id else None
            if req.status == "at_ho":
                for ln in lines_of(session, req.id):
                    line = session.get(SalesOrderLine, ln.so_line_id) if ln.so_line_id else None
                    if line is not None:
                        hold_at(session, line, po.shop_id, ln.qty, t)
                set_stage(session, order, "inward_qc", t)
            elif order is not None:
                session.flush()
                sync_shop(session, order, t)
                arrived(session, order, t)


def arrived(session: Session, order: SalesOrder, t) -> None:
    """Goods for an order reached its shop: once nothing more is coming and
    no lab work is left, it is ready for the customer to pick up."""
    from .workflow import set_stage
    if any(r.status in ACTIVE for r in for_order(session, order.id)):
        return
    from ..models import LabJob
    job = session.execute(select(LabJob).where(LabJob.order_id == order.id, LabJob.status != "cancelled")
                          .order_by(LabJob.id.desc())).scalars().first()
    if job and job.status not in ("ready", "delivered"):
        return
    if order.workflow_stage != "draft" or job:
        set_stage(session, order, "ready_for_pickup", t)


# ------------------------------------------------------- head office dispatch
def dispatchable(session: Session, req: StockRequest) -> str:
    """Why goods at head office cannot go to the shop yet, or '' when they can."""
    from ..models import LabJob, QualityCheck
    if req.status != "at_ho":
        return "the goods are not at head office"
    check = session.execute(select(QualityCheck).where(
        QualityCheck.stage == "inward", QualityCheck.stock_request_id == req.id)
        .order_by(QualityCheck.id.desc())).scalars().first()
    if not check or not check.passed:
        return "check the goods first"
    if req.order_id:
        job = session.execute(select(LabJob).where(LabJob.order_id == req.order_id, LabJob.status != "cancelled")
                              .order_by(LabJob.id.desc())).scalars().first()
        if job and job.lab_shop_id:
            return "the glasses are being made: they go to the shop after the final check"
    return ""


def dispatch(session: Session, req: StockRequest, user_id: int | None, courier: str = "",
             courier_ref: str = "") -> Transfer:
    """Head office sends checked goods on to the shop that asked."""
    why = dispatchable(session, req)
    if why:
        raise ValueError(why)
    ho = head_office_shop(session)
    return _ship(session, ho, req.shop_id, [req], user_id,
                 [(ln.product_id, ln.qty) for ln in lines_of(session, req.id)], req.order_id,
                 courier, courier_ref)


def dispatch_order(session: Session, order: SalesOrder, user_id: int | None, courier: str = "",
                   courier_ref: str = "") -> Transfer:
    """Finished glasses of an order (and everything else head office holds
    for it) go to the order's shop on one transfer."""
    from .reservations import of_order
    ho = head_office_shop(session)
    goods: dict[int, float] = {}
    for row in of_order(session, order.id):
        if row.shop_id == ho.id:
            goods[row.product_id] = goods.get(row.product_id, 0.0) + row.qty
    reqs = [r for r in for_order(session, order.id) if r.status == "at_ho"]
    if not goods and not reqs and not order.is_customer_own_frame:
        raise ValueError("head office holds nothing for this order")
    return _ship(session, ho, order.shop_id, reqs, user_id, sorted(goods.items()), order.id, courier, courier_ref)


def _ship(session: Session, ho: Shop, to_shop: int, reqs: list[StockRequest], user_id: int | None,
          goods: list[tuple[int, float]], order_id: int | None, courier: str = "",
          courier_ref: str = "") -> Transfer:
    from .reservations import move
    from .workflow import set_stage
    have = stock_map(session, shop_id=ho.id)
    for pid, q in in_transit_out(session, ho.id).items():
        have[pid] = have.get(pid, 0.0) - q
    for pid, q in goods:
        if q > have.get(pid, 0.0) + 1e-6:
            p = session.get(Product, pid)
            raise ValueError(f"head office has only {max(have.get(pid, 0.0), 0):g} of "
                             f"{p.name if p else pid} — {q:g} needed")
    order = session.get(SalesOrder, order_id) if order_id else None
    tr = Transfer(number=next_number(session, Transfer, "TRF"), from_shop=ho.id, to_shop=to_shop,
                  created_by=user_id or 0, order_id=order_id,
                  note=(f"Order {order.number}" if order else "Stock request " + ", ".join(r.number for r in reqs))[:200])
    with txn() as t:
        session.add(tr)
        session.flush()
        shop_supply.add_lines(session, tr, goods, for_order(session, order_id) if order_id else reqs)
        for pid, q in goods:
            if order_id:
                move(session, order_id, pid, ho.id, to_shop, q, t)
        capture(session, tr, "insert", t)
        for req in reqs:
            req.status, req.transfer_id, req.from_shop = "sent", tr.id, ho.id
            _handled(req, user_id, "")
            capture(session, req, "update", t)
        set_stage(session, order, "in_transit_to_branch", t)
    from .supply import ship_transfer
    ship_transfer(session, tr, courier, courier_ref)
    return tr


def send_for_fitting(session: Session, order: SalesOrder, user_id: int | None) -> Transfer:
    """The shop sends the frame it holds for an order to head office, where
    the lab fits the lenses into it."""
    from .reservations import move, of_order
    ho = head_office_shop(session)
    goods: dict[int, float] = {}
    for row in of_order(session, order.id):
        if row.shop_id == order.shop_id:
            p = session.get(Product, row.product_id)
            if p and p.kind == "frame":
                goods[row.product_id] = goods.get(row.product_id, 0.0) + row.qty
    if not goods:
        raise ValueError("this shop holds no frame for the order")
    tr = Transfer(number=next_number(session, Transfer, "TRF"), from_shop=order.shop_id, to_shop=ho.id,
                  created_by=user_id or 0, order_id=order.id, note=f"Frame for fitting, order {order.number}")
    with txn() as t:
        session.add(tr)
        session.flush()
        for pid, q in goods.items():
            p = session.get(Product, pid)
            session.add(TransferLine(transfer_id=tr.id, product_id=pid, qty=q, unit_cost=p.cost if p else 0.0))
            move(session, order.id, pid, order.shop_id, ho.id, q, t)
        capture(session, tr, "insert", t)
    from .supply import ship_transfer
    ship_transfer(session, tr)
    return tr
