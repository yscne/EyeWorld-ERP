"""Head office supply: shops ask the head office for stock.

A shop raises a stock request (by hand, or automatically for the lines of a
sales order it cannot fill from its own shelf). The head office sees every
request on its page and either
  - sends it, from its own stock or from another shop's: this makes an
    ordinary Transfer to the asking shop, which confirms it on arrival;
  - marks it "ordering" while it buys the goods in from a supplier, then
    sends it once they arrive;
  - or rejects it with a reply.
When the asking shop receives the transfer, the request is done.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Product, SalesOrder, SalesOrderLine, Shop, StockRequest,
                      StockRequestLine, Transfer, TransferLine)
from .common import next_number, stock_map
from .sync_capture import capture, txn

OPEN = ("pending", "ordering")
ACTIVE = ("pending", "ordering", "sent")
STATUS_LABEL = {"pending": "Waiting for head office", "ordering": "Head office is ordering it",
                "sent": "Sent — on the way", "received": "Received",
                "rejected": "Rejected", "cancelled": "Cancelled"}


# ------------------------------------------------------------- head office
def head_office(session: Session) -> Shop | None:
    return session.execute(select(Shop).where(Shop.is_head_office == True)  # noqa: E712
                           .order_by(Shop.id)).scalars().first()


def set_head_office(session: Session, *, shop_id: int | None = None, name: str = "",
                    address: str = "", phone: str = "") -> Shop:
    """Make an existing location the head office, or create a new one."""
    if head_office(session):
        raise ValueError("there is already a head office")
    if shop_id:
        shop = session.get(Shop, shop_id)
        if not shop or not shop.active:
            raise ValueError("pick an active location")
    else:
        from .shops import ensure_shop
        name = " ".join(str(name or "").split())[:120]
        if not name:
            raise ValueError("enter the head office name")
        code = "HO"
        n = 1
        while session.execute(select(Shop.id).where(Shop.code == code)).first():
            n += 1
            code = f"HO{n}"
        shop = ensure_shop(session, name=name, code=code, address=address, phone=phone)
    with txn() as t:
        shop.is_head_office = True
        capture(session, shop, "update", t)
    return shop


def is_head_office_user(user, ho: Shop | None) -> bool:
    """Head office staff: not tied to a shop, or tied to the head office."""
    return bool(ho) and (not user.shop_id or user.shop_id == ho.id)


# ---------------------------------------------------------------- requests
def lines_of(session: Session, req_id: int) -> list[StockRequestLine]:
    return list(session.execute(select(StockRequestLine).where(
        StockRequestLine.request_id == req_id).order_by(StockRequestLine.id)).scalars())


def for_order(session: Session, order_id: int) -> list[StockRequest]:
    return list(session.execute(select(StockRequest).where(StockRequest.order_id == order_id)
                                .order_by(StockRequest.id)).scalars())


def create_request(session: Session, *, shop_id: int, lines: list[dict], user_id: int | None,
                   order_id: int | None = None, from_shop: int | None = None,
                   note: str = "") -> StockRequest:
    """lines: [{product_id, qty, so_line_id?}]. from_shop: a shop the asking shop
    would like it from (the head office can still send it from elsewhere)."""
    ho = head_office(session)
    if not ho:
        raise ValueError("set up the head office first")
    if shop_id == ho.id:
        raise ValueError("the head office does not request stock from itself")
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
    active request already covers."""
    from .procurement import short_lines
    session.flush()
    asked: dict[int, float] = {}
    for req in for_order(session, order.id):
        if req.status in ACTIVE:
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
    """Ask the head office for what the order's shop is short of. None when
    nothing is short, or there is no head office (or the order is its own)."""
    ho = head_office(session)
    if not ho or order.shop_id == ho.id or order.status in ("completed", "cancelled"):
        return None
    session.flush()   # the order's own lines may not be written yet
    needs = order_needs(session, order)
    if not needs:
        return None
    return create_request(session, shop_id=order.shop_id, lines=needs, user_id=user_id,
                          order_id=order.id, note=note or f"For sales order {order.number}")


def _handled(req: StockRequest, user_id: int | None, reply: str) -> None:
    req.handled_by = user_id
    req.handled_at = datetime.utcnow()
    if reply:
        req.reply = str(reply).strip()[:300]


def send(session: Session, req: StockRequest, *, from_shop: int, user_id: int | None,
         reply: str = "") -> Transfer:
    """Send the request from a shop's stock (normally the head office's): an
    in-transit transfer to the asking shop."""
    if req.status not in OPEN:
        raise ValueError("this request has already been dealt with")
    src = session.get(Shop, from_shop)
    if not src or not src.active:
        raise ValueError("pick the location to send it from")
    if src.id == req.shop_id:
        raise ValueError("the goods cannot be sent from the shop that asked for them")
    have = stock_map(session, shop_id=src.id)
    lines = lines_of(session, req.id)
    for ln in lines:
        if ln.qty > have.get(ln.product_id, 0.0) + 1e-6:
            p = session.get(Product, ln.product_id)
            raise ValueError(f"{src.name} has only {have.get(ln.product_id, 0.0):g} of "
                             f"{p.name if p else ln.product_id} — {ln.qty:g} needed")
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
        req.status, req.transfer_id, req.from_shop = "sent", tr.id, src.id
        _handled(req, user_id, reply)
        capture(session, req, "update", t)
    return tr


def mark_ordering(session: Session, req: StockRequest, *, user_id: int | None,
                  reply: str = "") -> None:
    if req.status != "pending":
        raise ValueError("only a waiting request can be marked as being ordered")
    with txn() as t:
        req.status = "ordering"
        _handled(req, user_id, reply)
        capture(session, req, "update", t)


def reject(session: Session, req: StockRequest, *, user_id: int | None, reply: str) -> None:
    if req.status not in OPEN:
        raise ValueError("this request has already been dealt with")
    if not str(reply or "").strip():
        raise ValueError("say why the request is rejected, so the shop knows")
    with txn() as t:
        req.status = "rejected"
        _handled(req, user_id, reply)
        capture(session, req, "update", t)


def cancel(session: Session, req: StockRequest, *, user_id: int | None) -> None:
    """The asking shop withdraws a request the head office has not sent."""
    if req.status not in OPEN:
        raise ValueError("only a request that has not been sent can be cancelled")
    with txn() as t:
        req.status = "cancelled"
        req.handled_by, req.handled_at = user_id, datetime.utcnow()
        capture(session, req, "update", t)


def transfer_received(session: Session, transfer: Transfer, t=None) -> None:
    """Called when a transfer arrives: the requests it was sent for are done."""
    rows = session.execute(select(StockRequest).where(
        StockRequest.transfer_id == transfer.id, StockRequest.status == "sent")).scalars().all()
    for req in rows:
        req.status = "received"
        if t is not None:
            capture(session, req, "update", t)
