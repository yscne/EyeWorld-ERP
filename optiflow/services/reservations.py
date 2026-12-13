"""Stock held for sales orders.

When a shop takes an order for a frame it has on the shelf, that frame is
held for the order: the till will not sell it and it cannot be sent to
another shop. Goods head office brings in for an order are held for it too,
at head office and then at the shop. A hold follows the goods when they move
for the order (to head office for fitting and back), ends "consumed" when
the order is delivered and "released" when it is cancelled or the line goes.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (Product, SalesOrder, SalesOrderLine, StockRequest, StockRequestLine,
                      StockReservation)
from .sync_capture import capture, txn


def held(session: Session, shop_id: int | None = None, except_order: int | None = None) -> dict:
    """Qty held. Keyed by product id for one shop, else by (shop id, product id)."""
    stmt = (select(StockReservation.shop_id, StockReservation.product_id, func.sum(StockReservation.qty))
            .where(StockReservation.status == "active")
            .group_by(StockReservation.shop_id, StockReservation.product_id))
    if shop_id is not None:
        stmt = stmt.where(StockReservation.shop_id == shop_id)
    if except_order:
        stmt = stmt.where(StockReservation.order_id != except_order)
    out = {}
    for sid, pid, q in session.execute(stmt):
        out[pid if shop_id is not None else (sid, pid)] = float(q or 0.0)
    return out


def holders(session: Session, shop_id: int, product_id: int) -> list[str]:
    """Numbers of the orders holding a product at a shop."""
    return list(session.execute(
        select(SalesOrder.number).join(StockReservation, StockReservation.order_id == SalesOrder.id)
        .where(StockReservation.status == "active", StockReservation.shop_id == shop_id,
               StockReservation.product_id == product_id, StockReservation.qty > 0)
        .distinct()).scalars())


def of_order(session: Session, order_id: int) -> list[StockReservation]:
    return list(session.execute(select(StockReservation).where(
        StockReservation.order_id == order_id, StockReservation.status == "active",
        StockReservation.qty > 0).order_by(StockReservation.id)).scalars())


def _end(session: Session, row: StockReservation, status: str, t) -> None:
    row.status, row.ended_at = status, datetime.utcnow()
    capture(session, row, "update", t)
    session.flush()


def _set(session: Session, line: SalesOrderLine, order_id: int, shop_id: int, qty: float, t) -> None:
    """The active hold of one line at one shop becomes qty (0 ends it)."""
    rows = list(session.execute(select(StockReservation).where(
        StockReservation.so_line_id == line.id, StockReservation.shop_id == shop_id,
        StockReservation.status == "active")).scalars())
    row, extra = (rows[0], rows[1:]) if rows else (None, [])
    for r in extra:
        _end(session, r, "released", t)
    qty = round(max(qty, 0.0), 4)
    if qty <= 1e-9:
        if row:
            _end(session, row, "released", t)
        return
    if row is None:
        row = StockReservation(order_id=order_id, so_line_id=line.id, shop_id=shop_id,
                               product_id=line.product_id, qty=qty)
        session.add(row)
        session.flush()
        capture(session, row, "insert", t)
    elif abs(row.qty - qty) > 1e-9 or row.order_id != order_id:
        row.qty, row.order_id = qty, order_id
        capture(session, row, "update", t)


def _arrived_for(session: Session, line_id: int) -> float:
    """Qty of head office requests for this line that reached the shop."""
    return float(session.execute(
        select(func.coalesce(func.sum(StockRequestLine.qty), 0.0))
        .join(StockRequest, StockRequest.id == StockRequestLine.request_id)
        .where(StockRequestLine.so_line_id == line_id, StockRequest.status == "received")).scalar() or 0.0)


def sync_shop(session: Session, order: SalesOrder, t=None) -> None:
    """Hold at the order's shop what its undelivered lines still need and the
    shop has free; what is held for the order elsewhere counts as covered.
    A line marked for head office to order holds only what came for it."""
    if t is None:
        with txn() as t2:
            return sync_shop(session, order, t2)
    if order.status in ("completed", "cancelled"):
        release_order(session, order, t)
        return
    from .stock_requests import in_transit_out
    from .common import stock_map
    session.flush()
    lines = list(session.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order.id).order_by(SalesOrderLine.id)).scalars())
    kinds = dict(session.execute(select(Product.id, Product.kind).where(
        Product.id.in_([ln.product_id for ln in lines] or [0]))).all())
    free = stock_map(session, shop_id=order.shop_id)
    for pid, q in in_transit_out(session, order.shop_id).items():
        free[pid] = free.get(pid, 0.0) - q
    for pid, q in held(session, order.shop_id, except_order=order.id).items():
        free[pid] = free.get(pid, 0.0) - q
    away = dict(session.execute(
        select(StockReservation.so_line_id, func.sum(StockReservation.qty))
        .where(StockReservation.order_id == order.id, StockReservation.status == "active",
               StockReservation.shop_id != order.shop_id)
        .group_by(StockReservation.so_line_id)).all())
    for ln in lines:
        if kinds.get(ln.product_id, "service") == "service":
            _set(session, ln, order.id, order.shop_id, 0, t)
            continue
        want = max(ln.qty - (ln.delivered_qty or 0) - float(away.get(ln.id) or 0.0), 0.0)
        if ln.force_order:
            want = min(want, _arrived_for(session, ln.id))
        give = min(want, max(free.get(ln.product_id, 0.0), 0.0))
        free[ln.product_id] = free.get(ln.product_id, 0.0) - give
        _set(session, ln, order.id, order.shop_id, give, t)


def hold_at(session: Session, line: SalesOrderLine, shop_id: int, qty: float, t) -> None:
    """Add qty to a line's hold at a shop (goods head office brought in for it)."""
    row = session.execute(select(StockReservation).where(
        StockReservation.so_line_id == line.id, StockReservation.shop_id == shop_id,
        StockReservation.status == "active")).scalars().first()
    _set(session, line, line.order_id, shop_id, (row.qty if row else 0.0) + qty, t)


def move(session: Session, order_id: int, product_id: int, from_shop: int, to_shop: int,
         qty: float, t) -> float:
    """Goods of an order are sent between shops: their hold goes with them.
    Returns the qty moved."""
    left = qty
    for row in session.execute(select(StockReservation).where(
            StockReservation.order_id == order_id, StockReservation.product_id == product_id,
            StockReservation.shop_id == from_shop, StockReservation.status == "active")
            .order_by(StockReservation.id)).scalars().all():
        if left <= 1e-9:
            break
        take = min(row.qty, left)
        line = session.get(SalesOrderLine, row.so_line_id)
        _set(session, line, order_id, from_shop, row.qty - take, t)
        if line is not None:
            hold_at(session, line, to_shop, take, t)
        left -= take
    return qty - left


def consume(session: Session, order: SalesOrder, delivered: dict[int, float], t) -> None:
    """Delivered goods leave the hold at the order's shop."""
    for line_id, q in delivered.items():
        for row in session.execute(select(StockReservation).where(
                StockReservation.so_line_id == line_id, StockReservation.shop_id == order.shop_id,
                StockReservation.status == "active")).scalars().all():
            take = min(row.qty, q)
            if take <= 1e-9:
                continue
            if take >= row.qty - 1e-9:
                _end(session, row, "consumed", t)
            else:
                row.qty = round(row.qty - take, 4)
                capture(session, row, "update", t)
                done = StockReservation(order_id=row.order_id, so_line_id=row.so_line_id,
                                        shop_id=row.shop_id, product_id=row.product_id, qty=take,
                                        status="consumed", ended_at=datetime.utcnow())
                session.add(done)
                session.flush()
                capture(session, done, "insert", t)
            q -= take
    session.flush()


def release_order(session: Session, order: SalesOrder, t) -> int:
    rows = list(session.execute(select(StockReservation).where(
        StockReservation.order_id == order.id, StockReservation.status == "active")).scalars())
    rows = [r for r in rows if r.status == "active"]   # not ended earlier in this transaction
    for row in rows:
        _end(session, row, "released", t)
    session.flush()
    return len(rows)
