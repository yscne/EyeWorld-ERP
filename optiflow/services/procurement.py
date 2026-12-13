"""Back-to-back procurement: sales orders that trigger purchases.

One sales order can need items from several suppliers — the wizard groups
the selected short lines by supplier and creates ONE purchase order per
supplier, each traced back to the originating sales-order lines:

    SO-123 ─┬─ PO-456 (Essilor: rx lens)      via so_purchase_links
            └─ PO-457 (Marchon: frame)        + po_lines.source_so_line_id

Goods arrive through the normal PO → GRN pipeline (stock, moving-average
cost, payables and accounting unchanged); this module only adds the
trigger, the trace and the promised-date rollup.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (POLine, PurchaseOrder, SOPurchaseLink, SalesOrder,
                      SalesOrderLine, Supplier)
from . import purchasing as purch_svc
from .sync_capture import capture, txn

OPEN_PO_STATUSES = ("submitted", "partial")


def line_outstanding(line: SalesOrderLine) -> float:
    """Qty still owed to the customer on this SO line."""
    return max(0.0, float(line.qty) - float(line.delivered_qty or 0))


def already_ordered(session: Session, so_line_id: int) -> float:
    """Qty already placed on open (submitted/partial) POs for this line."""
    q = session.execute(
        select(func.coalesce(func.sum(POLine.qty), 0.0))
        .join(PurchaseOrder, PurchaseOrder.id == POLine.po_id)
        .where(POLine.source_so_line_id == so_line_id,
               PurchaseOrder.status.in_(OPEN_PO_STATUSES))
    ).scalar()
    return float(q or 0.0)


def brought_in(session: Session, so_line_id: int) -> float:
    """Qty ordered (sent POs, received or not) or sent from another shop for
    this SO line. Drafts and cancelled POs do not count."""
    from ..models import StockRequest, StockRequestLine
    po_qty = session.execute(
        select(func.coalesce(func.sum(POLine.qty), 0.0))
        .join(PurchaseOrder, PurchaseOrder.id == POLine.po_id)
        .where(POLine.source_so_line_id == so_line_id,
               PurchaseOrder.status.in_(("submitted", "partial", "received", "closed")))
    ).scalar() or 0.0
    sent_qty = session.execute(
        select(func.coalesce(func.sum(StockRequestLine.qty), 0.0))
        .join(StockRequest, StockRequest.id == StockRequestLine.request_id)
        .where(StockRequestLine.so_line_id == so_line_id,
               StockRequest.status.in_(("sent", "received")), StockRequest.transfer_id.is_not(None))
    ).scalar() or 0.0
    return float(po_qty) + float(sent_qty)


def short_lines(session: Session, order: SalesOrder) -> list[dict]:
    """SO lines that still need buying, with procurement status.

    A line needs buying when the owed qty exceeds what is already on open
    POs plus what the shop has on the shelf. Returns
    [{line, product_id, outstanding, on_order, stock, to_buy}] where
    to_buy = outstanding - on_order - stock (what the wizard pre-fills).
    """
    from .common import stock_on_hand
    lines = session.execute(
        select(SalesOrderLine)
        .where(SalesOrderLine.order_id == order.id)
        .order_by(SalesOrderLine.id)
    ).scalars().all()
    out = []
    for ln in lines:
        outstanding = line_outstanding(ln)
        if outstanding <= 0:
            continue
        on_order = already_ordered(session, ln.id)
        if ln.force_order:
            # bought in for this line whatever the shelf holds: only what was
            # already ordered or sent for the line itself counts, received too
            stock = 0.0
            to_buy = max(0.0, min(outstanding, float(ln.qty) - brought_in(session, ln.id)))
        else:
            from .reservations import held
            others = held(session, order.shop_id, except_order=order.id).get(ln.product_id, 0.0)
            stock = max(0.0, stock_on_hand(session, ln.product_id, order.shop_id) - others)
            to_buy = max(0.0, outstanding - on_order - stock)
        if to_buy <= 0:
            continue
        out.append({
            "line": ln,
            "product_id": ln.product_id,
            "outstanding": outstanding,
            "on_order": on_order,
            "stock": stock,
            "to_buy": to_buy,
        })
    return out


def supplier_candidates(session: Session, product_id: int) -> list[Supplier]:
    """Active suppliers, best first: the last supplier this product was
    bought from, then everyone else alphabetically."""
    last = session.execute(
        select(Supplier)
        .join(PurchaseOrder, PurchaseOrder.supplier_id == Supplier.id)
        .join(POLine, POLine.po_id == PurchaseOrder.id)
        .where(POLine.product_id == product_id)
        .order_by(PurchaseOrder.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    actives = session.execute(
        select(Supplier).where(Supplier.active == True)  # noqa: E712
        .order_by(Supplier.name)
    ).scalars().all()
    if last and last in actives:
        actives.remove(last)
        actives.insert(0, last)
    return actives


def last_cost(session: Session, product_id: int) -> float | None:
    """Most recent purchase unit cost for the product (hint in the wizard)."""
    q = session.execute(
        select(POLine.unit_cost)
        .where(POLine.product_id == product_id)
        .order_by(POLine.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return float(q) if q is not None else None


def create_purchases_for_order(
    session: Session, *, order: SalesOrder, user_id: int,
    selections: list[dict],
) -> list[PurchaseOrder]:
    """Create one PO per supplier from wizard selections.

    selections: [{so_line_id, supplier_id, qty, unit_cost?, expected?}]
    Every PO line keeps source_so_line_id and every PO is recorded in
    so_purchase_links for traceability and the promised-date rollup.
    """
    by_supplier: dict[int, list[dict]] = {}
    for sel in selections:
        qty = float(sel.get("qty", 0) or 0)
        if qty <= 0:
            continue
        line = session.get(SalesOrderLine, int(sel["so_line_id"]))
        if not line or line.order_id != order.id:
            continue
        by_supplier.setdefault(int(sel["supplier_id"]), []).append({
            "sel": sel,
            "line": line,
            "qty": qty,
        })

    created: list[PurchaseOrder] = []
    for supplier_id, items in by_supplier.items():
        expected_dates = [s["sel"].get("expected") for s in items
                          if s["sel"].get("expected")]
        po_lines_payload = []
        for it in items:
            entry = {"product_id": it["line"].product_id, "qty": it["qty"]}
            cost = float(it["sel"].get("unit_cost", 0) or 0)
            if cost > 0:
                entry["unit_cost"] = cost
            po_lines_payload.append(entry)
        po = purch_svc.create_po(
            session,
            shop_id=order.shop_id,
            supplier_id=supplier_id,
            user_id=user_id,
            lines=po_lines_payload,
            note=f"For {order.number}" + (f" / {order.note}" if order.note else ""),
            expected=max(expected_dates) if expected_dates else None, sales_order_id=order.id,
        )
        # stamp trace onto the PO lines
        po_lines = session.execute(
            select(POLine).where(POLine.po_id == po.id)
        ).scalars().all()
        for pl, it in zip(po_lines, items):
            pl.source_so_line_id = it["line"].id
            capture(session, pl, "update")
        # link row: add + flush first so uuid default fires, then capture
        link = SOPurchaseLink(sales_order_id=order.id, po_id=po.id,
                              created_by=user_id)
        session.add(link)
        session.flush()
        capture(session, link, "insert")
        created.append(po)
    session.flush()
    return created


def linked_pos(session: Session, order: SalesOrder) -> list[PurchaseOrder]:
    """All POs triggered by this order, newest first."""
    rows = session.execute(
        select(PurchaseOrder)
        .join(SOPurchaseLink, SOPurchaseLink.po_id == PurchaseOrder.id)
        .where(SOPurchaseLink.sales_order_id == order.id)
        .order_by(PurchaseOrder.id.desc())
    ).scalars().all()
    return rows


def promised_date(session: Session, order: SalesOrder) -> datetime | None:
    """Best customer-facing promise: the furthest expected date among the
    order's still-open linked POs; None when nothing is on order."""
    q = session.execute(
        select(func.max(PurchaseOrder.expected_date))
        .join(SOPurchaseLink, SOPurchaseLink.po_id == PurchaseOrder.id)
        .where(SOPurchaseLink.sales_order_id == order.id,
               PurchaseOrder.status.in_(OPEN_PO_STATUSES))
    ).scalar()
    return q
