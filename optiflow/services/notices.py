"""Notices from head office to a shop's staff, shown on the shop's dashboard
and on the sales order they are about."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import PurchaseOrder, SalesOrder, Shop, ShopNotice, StockRequest, Supplier
from .sync_capture import capture, txn


def post(session: Session, *, shop_id: int, title: str, body: str = "", link: str = "",
         kind: str = "info", user_id: int | None = None) -> ShopNotice:
    n = ShopNotice(shop_id=shop_id, kind=kind, title=title[:200], body=body,
                   link=link[:200], created_by=user_id)
    with txn() as t:
        session.add(n)
        session.flush()
        capture(session, n, "insert", t)
    return n


def unread(session: Session, shop_ids: list[int] | None, limit: int = 20) -> list[ShopNotice]:
    """Unread notices for these shops (None: every shop)."""
    stmt = select(ShopNotice).where(ShopNotice.read_at.is_(None))
    if shop_ids is not None:
        stmt = stmt.where(ShopNotice.shop_id.in_(shop_ids or [-1]))
    return list(session.execute(stmt.order_by(ShopNotice.id.desc()).limit(limit)).scalars())


def unread_count(session: Session, shop_ids: list[int] | None) -> int:
    stmt = select(func.count()).select_from(ShopNotice).where(ShopNotice.read_at.is_(None))
    if shop_ids is not None:
        stmt = stmt.where(ShopNotice.shop_id.in_(shop_ids or [-1]))
    return int(session.execute(stmt).scalar() or 0)


def mark_read(session: Session, notice: ShopNotice, user_id: int | None) -> None:
    if notice.read_at:
        return
    with txn() as t:
        notice.read_at, notice.read_by = datetime.utcnow(), user_id
        capture(session, notice, "update", t)


def po_message(session: Session, po: PurchaseOrder, req: StockRequest | None) -> str:
    """One line the shop (and a WhatsApp message) can read: what was ordered,
    for which sales order, when it should arrive and how to track it."""
    order = session.get(SalesOrder, (req.order_id if req else 0) or po.sales_order_id or 0)
    sup = session.get(Supplier, po.supplier_id) if po.supplier_id else None
    ref = (req.ref_no if req else "") or po.ref_no
    bits = [(f"Reference {ref}: p" if ref else "P") + f"urchase order {po.number}"]
    if order:
        bits[0] += f" for sales order {order.number}"
    bits[0] += " has been sent" + (f" to {sup.name}" if sup else "") + "."
    bits.append("Expected delivery: " + (po.expected_date.strftime("%d/%m/%Y")
                                         if po.expected_date else "not known yet") + ".")
    if po.tracking_no:
        bits.append(f"Tracking no: {po.tracking_no}.")
    return " ".join(bits)


def po_sent(session: Session, po: PurchaseOrder, req: StockRequest | None,
            user_id: int | None, update: bool = False) -> ShopNotice:
    order_id = (req.order_id if req else None) or po.sales_order_id
    return post(session, shop_id=req.shop_id if req else po.shop_id, kind="po_update" if update else "po_sent",
                title=("Delivery details updated: " if update else "Ordered by head office: ")
                + ((req.ref_no if req else "") or po.ref_no or po.number),
                body=po_message(session, po, req),
                link=f"/orders/{order_id}" if order_id else f"/stock-requests?ref={po.ref_no}",
                user_id=user_id)


def sent(session: Session, req: StockRequest, src: Shop, user_id: int | None) -> ShopNotice:
    """Head office sent the goods from another shop."""
    return post(session, shop_id=req.shop_id, kind="sent", user_id=user_id,
                title=f"Sent by head office: {req.ref_no}",
                body=f"Reference {req.ref_no}: the goods for {req.number} are on the way from {src.name}."
                     + (f" {req.reply}" if req.reply else ""),
                link=f"/orders/{req.order_id}" if req.order_id else f"/stock-requests?ref={req.ref_no}")


def whatsapp_link(session: Session, po: PurchaseOrder, req: StockRequest | None) -> str:
    """wa.me link to the shop's phone with the PO message filled in; '' when the
    shop has no phone on file."""
    from urllib.parse import quote
    shop = session.get(Shop, req.shop_id if req else po.shop_id)
    digits = "".join(ch for ch in (shop.phone if shop else "") or "" if ch.isdigit())
    if len(digits) < 7:
        return ""
    if len(digits) == 10:
        digits = "91" + digits   # Indian mobile without country code
    return f"https://wa.me/{digits}?text={quote(po_message(session, po, req))}"
