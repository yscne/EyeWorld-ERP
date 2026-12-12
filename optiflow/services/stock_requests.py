"""Head office supply: shops ask the head office for stock.

The head office is a person (role ``head_office``, not tied to a shop), not a
location. A shop raises a stock request, by hand or automatically for the lines
of a sales order it cannot fill from its own shelf. The head office sees every
request on its page and
  - sends it from another shop's stock: an ordinary Transfer to the asking
    shop, which the shop receives when the goods arrive;
  - orders it from a supplier: a purchase order delivered straight to the
    asking shop (linked to the sales order behind it), which the shop
    receives when the goods arrive;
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
from .common import next_number, stock_map
from .numbering import next_reference
from .sync_capture import capture, txn

OPEN = ("pending",)                       # waiting for the head office
ACTIVE = ("pending", "sent", "ordered")   # not finished yet
# "ordering" is a status from the first version (a label with no purchase order)
STATUS_LABEL = {"pending": "Waiting for head office", "ordering": "Head office is ordering it",
                "ordered": "Ordered from supplier", "sent": "Sent — on the way",
                "received": "Received", "rejected": "Rejected", "cancelled": "Cancelled"}


# ------------------------------------------------------------- who is who
def is_head_office_user(user) -> bool:
    """The head office: may move stock between shops and is not tied to one."""
    from .. import auth
    return bool(user) and not user.shop_id and auth.has_perm(user, "transfers")


def retire_head_office_shops(session: Session) -> int:
    """The first version made the head office a shop. It is a person now: unmark
    such shops, and close the ones nothing was ever recorded against."""
    from ..models import GRN, Sale
    rows = session.execute(select(Shop).where(Shop.is_head_office == True)).scalars().all()  # noqa: E712
    for shop in rows:
        used = any(session.execute(select(func.count()).select_from(m).where(col == shop.id)).scalar()
                   for m, col in ((StockMove, StockMove.shop_id), (Sale, Sale.shop_id),
                                  (SalesOrder, SalesOrder.shop_id), (PurchaseOrder, PurchaseOrder.shop_id),
                                  (GRN, GRN.shop_id), (Transfer, Transfer.from_shop),
                                  (Transfer, Transfer.to_shop), (StockRequest, StockRequest.shop_id)))
        with txn() as t:
            shop.is_head_office = False
            if not used:
                shop.active = False
            capture(session, shop, "update", t)
    return len(rows)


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


def available_map(session: Session, shop_id: int) -> dict[int, float]:
    """On hand at a shop minus what is already on its way out of it."""
    have = stock_map(session, shop_id=shop_id)
    for pid, q in in_transit_out(session, shop_id).items():
        have[pid] = have.get(pid, 0.0) - q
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
    eye = {"od": "Right", "os": "Left", "ou": "Both", "r": "Right", "l": "Left"}.get(
        (so_line.rx_eye or "").lower(), so_line.rx_eye or "")
    bits = []
    for label, val, fmt in (("SPH", so_line.rx_sph, "{:+.2f}"), ("CYL", so_line.rx_cyl, "{:+.2f}"),
                            ("Axis", so_line.rx_axis, "{:g}"), ("Add", so_line.rx_add, "{:+.2f}")):
        if val is not None:
            bits.append(f"{label} {fmt.format(val)}")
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
        for pid, qty, so_line in clean:
            ln = StockRequestLine(request_id=req.id, product_id=pid, qty=qty,
                                  so_line_id=int(so_line) if so_line else None)
            session.add(ln)
            session.flush()
            capture(session, ln, "insert", t)
    return req


def order_needs(session: Session, order: SalesOrder) -> list[dict]:
    """Lines of a sales order the shop cannot fill from its shelf and that no
    request still in hand already covers. Goods ordered from a supplier are on
    a purchase order, which short_lines already counts."""
    from .procurement import short_lines
    session.flush()
    asked: dict[int, float] = {}
    for req in for_order(session, order.id):
        if req.status in ("pending", "ordering", "sent"):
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
    if not needs:
        return None
    req = create_request(session, shop_id=order.shop_id, lines=needs, user_id=user_id,
                         order_id=order.id, note=note or f"For sales order {order.number}")
    draft_po(session, req, user_id)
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
    po = create_po(session, shop_id=req.shop_id, supplier_id=0, user_id=user_id or 0,
                   lines=[{"product_id": ln.product_id, "qty": ln.qty, "unit_cost": cost(ln.product_id),
                           "source_so_line_id": ln.so_line_id} for ln in lines],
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


def _handled(req: StockRequest, user_id: int | None, reply: str) -> None:
    req.handled_by = user_id
    req.handled_at = datetime.utcnow()
    if reply:
        req.reply = str(reply).strip()[:300]


def _check_open(req: StockRequest) -> None:
    if req.status not in ("pending", "ordering"):
        raise ValueError("this request has already been dealt with")


def send(session: Session, req: StockRequest, *, from_shop: int, user_id: int | None,
         reply: str = "") -> Transfer:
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
    for ln in lines:
        if ln.qty > have.get(ln.product_id, 0.0) + 1e-6:
            p = session.get(Product, ln.product_id)
            raise ValueError(f"{src.name} has only {max(have.get(ln.product_id, 0.0), 0):g} of "
                             f"{p.name if p else ln.product_id} free to send — {ln.qty:g} needed")
        have[ln.product_id] = have.get(ln.product_id, 0.0) - ln.qty
    tr = Transfer(number=next_number(session, Transfer, "TRF"), from_shop=src.id,
                  to_shop=req.shop_id, created_by=user_id or 0,
                  note=f"Stock request {req.number}")
    with txn() as t:
        session.add(tr)
        session.flush()
        for ln in lines:
            p = session.get(Product, ln.product_id)
            session.add(TransferLine(transfer_id=tr.id, product_id=ln.product_id,
                                     qty=ln.qty, unit_cost=p.cost if p else 0.0))
        capture(session, tr, "insert", t)
        _drop_draft(session, req, t)
        req.status, req.transfer_id, req.from_shop = "sent", tr.id, src.id
        req.ref_no = next_reference(session, req.shop_id)
        _handled(req, user_id, reply)
        capture(session, req, "update", t)
    from . import notices
    notices.sent(session, req, src, user_id)
    return tr


def order_from_supplier(session: Session, req: StockRequest, *, supplier_id: int,
                        user_id: int | None, costs: dict | None = None,
                        expected: datetime | None = None, reply: str = "",
                        tracking: str = "") -> PurchaseOrder:
    """Buy the request in: one purchase order, delivered to the asking shop.
    A request for a sales order is linked to it, so the order shows the
    purchase and its expected date."""
    _check_open(req)
    sup = session.get(Supplier, supplier_id) if supplier_id else None
    if not sup:
        raise ValueError("pick the supplier to order from")
    costs = costs or {}
    lines = lines_of(session, req.id)
    if not lines:
        raise ValueError("this request has no lines")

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

    order = session.get(SalesOrder, req.order_id) if req.order_id else None
    draft = draft_of(session, req)
    if draft:
        # the back-order draft becomes the real purchase order
        by_line = {ln.so_line_id: ln for ln in lines}
        total = 0.0
        with txn() as t:
            for pl in session.execute(select(POLine).where(POLine.po_id == draft.id)).scalars():
                rl = by_line.get(pl.source_so_line_id)
                if rl is not None:
                    pl.unit_cost = cost_of(rl)
                total += pl.qty * pl.unit_cost
                capture(session, pl, "update", t)
            draft.supplier_id, draft.total = sup.id, round(total, 2)
            draft.expected_date = expected or draft.expected_date
            draft.tracking_no = str(tracking or "").strip()[:80]
            draft.status, draft.sent_at = "submitted", datetime.utcnow()
            draft.ref_no = next_reference(session, draft.shop_id)
            draft.created_by = user_id or draft.created_by
            capture(session, draft, "update", t)
        po = draft
    elif order and all(ln.so_line_id for ln in lines):
        from .procurement import create_purchases_for_order
        pos = create_purchases_for_order(session, order=order, user_id=user_id or 0, selections=[
            {"so_line_id": ln.so_line_id, "supplier_id": sup.id, "qty": ln.qty,
             "unit_cost": cost_of(ln), "expected": expected} for ln in lines])
        if not pos:
            raise ValueError("the sales order lines behind this request are gone")
        po = pos[0]
    else:
        from .purchasing import create_po
        po = create_po(session, shop_id=req.shop_id, supplier_id=sup.id, user_id=user_id or 0,
                       lines=[{"product_id": ln.product_id, "qty": ln.qty, "unit_cost": cost_of(ln)}
                              for ln in lines],
                       note=f"Stock request {req.number}", expected=expected)
    with txn() as t:
        req.status, req.po_id, req.ref_no = "ordered", po.id, po.ref_no
        _handled(req, user_id, reply)
        capture(session, req, "update", t)
    if not draft:
        po.tracking_no = str(tracking or "").strip()[:80]
        po.sent_at = datetime.utcnow()
    from . import notices
    notices.po_sent(session, po, req, user_id)
    return po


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
    req = session.execute(select(StockRequest).where(StockRequest.po_id == po.id)).scalars().first()
    from . import notices
    notices.po_sent(session, po, req, user_id, update=True)


def reject(session: Session, req: StockRequest, *, user_id: int | None, reply: str) -> None:
    _check_open(req)
    if not str(reply or "").strip():
        raise ValueError("say why the request is rejected, so the shop knows")
    with txn() as t:
        _drop_draft(session, req, t)
        req.status = "rejected"
        _handled(req, user_id, reply)
        capture(session, req, "update", t)


def cancel(session: Session, req: StockRequest, *, user_id: int | None) -> None:
    """The asking shop withdraws a request the head office has not acted on."""
    if req.status not in ("pending", "ordering"):
        raise ValueError("only a request the head office has not acted on can be cancelled")
    with txn() as t:
        _drop_draft(session, req, t)
        req.status = "cancelled"
        req.handled_by, req.handled_at = user_id, datetime.utcnow()
        capture(session, req, "update", t)


# ------------------------------------------------------------------ arrival
def receive_transfer(session: Session, tr: Transfer) -> None:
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
                      note="Received at the shop")
    po_received(session, po)
    return grn


def receive(session: Session, req: StockRequest, user_id: int | None = None) -> None:
    """The asking shop confirms the goods of its request arrived."""
    if req.status == "sent" and req.transfer_id:
        tr = session.get(Transfer, req.transfer_id)
        if not tr:
            raise ValueError("the transfer for this request is gone")
        receive_transfer(session, tr)
    elif req.status == "ordered" and req.po_id:
        po = session.get(PurchaseOrder, req.po_id)
        if not po:
            raise ValueError("the purchase order for this request is gone")
        receive_po(session, po, user_id)
    else:
        raise ValueError("nothing is on the way for this request")


def transfer_received(session: Session, transfer: Transfer, t=None) -> None:
    """Called when a transfer arrives: the requests it was sent for are done."""
    rows = session.execute(select(StockRequest).where(
        StockRequest.transfer_id == transfer.id, StockRequest.status == "sent")).scalars().all()
    for req in rows:
        req.status = "received"
        if t is not None:
            capture(session, req, "update", t)


def po_received(session: Session, po: PurchaseOrder) -> None:
    """Called after goods arrive on a purchase order: once all of it is in,
    the requests it was ordered for are done."""
    session.flush()
    if po.status not in ("received", "closed"):
        return
    rows = session.execute(select(StockRequest).where(
        StockRequest.po_id == po.id, StockRequest.status == "ordered")).scalars().all()
    if rows:
        with txn() as t:
            for req in rows:
                req.status = "received"
                capture(session, req, "update", t)
