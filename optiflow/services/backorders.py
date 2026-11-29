"""POS backorders: capture unfulfilled demand and procure it.

Flow (closes the 'sell anyway (backorder)' gap):
  1. POS sale line exceeds stock-on-hand  -> record_backorders() writes a
     Backorder row for the shortfall.
  2. Manager opens /backorders -> 'Create POs' -> create_purchase_orders()
     groups open backorders per product by the supplier's last purchase
     (fallback: first active supplier) and raises one submitted PO each.
  3. GRN received against that PO -> fulfil_from_grn() marks matching
     backorders received (FIFO).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Backorder, GRN, GRNLine, POLine, Product,
                      PurchaseInvoice, SaleLine, Supplier)
from .common import next_number
from .sync_capture import capture, txn


def record_backorders(session: Session, sale, sale_line, shop_id: int,
                      shortfall: float) -> Backorder:
    """Attach a backorder row to a POS sale line sold beyond stock."""
    bo = Backorder(
        number=next_number(session, Backorder, "BO"),
        shop_id=shop_id, sale_id=sale.id, sale_line_id=sale_line.id,
        customer_id=sale.customer_id, product_id=sale_line.product_id,
        qty=round(shortfall, 3), status="open",
        note=f"sale {sale.number}",
    )
    session.add(bo)
    session.flush()
    capture(session, bo, "insert")
    return bo


def open_rows(session: Session, shop_id: int | None = None) -> list[Backorder]:
    q = (select(Backorder)
         .where(Backorder.status.in_(["open", "ordered"]))
         .order_by(Backorder.created_at))
    if shop_id:
        q = q.where(Backorder.shop_id == shop_id)
    return list(session.execute(q).scalars())


def _preferred_supplier(session: Session, product_id: int) -> Supplier:
    """Supplier of the most recent purchase invoice for the product;
    falls back to the first active supplier."""
    inv = session.execute(
        select(PurchaseInvoice)
        .join(GRN, PurchaseInvoice.grn_id == GRN.id)
        .join(GRNLine, GRNLine.grn_id == GRN.id)
        .where(GRNLine.product_id == product_id)
        .order_by(PurchaseInvoice.created_at.desc()).limit(1)
    ).scalars().first()
    if inv:
        sup = session.get(Supplier, inv.supplier_id)
        if sup:
            return sup
    return session.execute(
        select(Supplier).where(Supplier.active == True)  # noqa: E712
        .order_by(Supplier.id).limit(1)).scalars().first()


def create_purchase_orders(session: Session, *, shop_id: int, user_id: int,
                           rows: list[Backorder] | None = None) -> list[dict]:
    """Raise one PO per supplier for the given open backorders (default: all
    open in shop). Products with no resolvable supplier are reported."""
    if rows is None:
        rows = [b for b in open_rows(session, shop_id) if b.status == "open"]
    if not rows:
        return []
    by_supplier: dict[int, list[Backorder]] = {}
    skipped: list[int] = []
    for bo in rows:
        sup = _preferred_supplier(session, bo.product_id)
        if sup is None:
            skipped.append(bo.id)
            continue
        by_supplier.setdefault(sup.id, []).append(bo)
    created = []
    from ..models import PurchaseOrder
    from .purchasing import create_po
    for sup_id, bos in by_supplier.items():
        lines, used = [], []
        for bo in bos:
            p = session.get(Product, bo.product_id)
            lines.append({"product_id": bo.product_id, "qty": bo.qty,
                          "unit_cost": p.cost if p else 0.0})
            used.append(bo)
        po = create_po(session, shop_id=shop_id, supplier_id=sup_id,
                       user_id=user_id, lines=lines,
                       note="backorder procurement: " +
                            ", ".join(b.number for b in used))
        for bo in used:
            bo.status = "ordered"
            bo.po_id = po.id
            session.flush()
            capture(session, bo, "update")
        created.append({"po_id": po.id, "number": po.number,
                        "supplier_id": sup_id,
                        "backorders": [b.number for b in used]})
    if skipped:
        created.append({"skipped_no_supplier": skipped})
    return created


def fulfil_from_grn(session: Session, grn: GRN, when: datetime | None = None) -> int:
    """Mark open/ordered backorders received for every GRN line (FIFO)."""
    fulfilled = 0
    for ln in session.execute(
            select(GRNLine).where(GRNLine.grn_id == grn.id)).scalars():
        remaining = float(ln.qty)
        bos = session.execute(
            select(Backorder)
            .where(Backorder.product_id == ln.product_id,
                   Backorder.shop_id == grn.shop_id,
                   Backorder.status.in_(["open", "ordered"]))
            .order_by(Backorder.created_at)).scalars().all()
        for bo in bos:
            if remaining <= 0.009:
                break
            need = float(bo.qty) - float(bo.qty_received)
            if need <= 0.009:
                continue
            take = min(need, remaining)
            bo.qty_received = round(float(bo.qty_received) + take, 3)
            remaining = round(remaining - take, 3)
            if bo.qty_received >= float(bo.qty) - 0.009:
                bo.status = "received"
                bo.received_at = when or datetime.utcnow()
            session.flush()
            capture(session, bo, "update")
            fulfilled += 1
    return fulfilled
