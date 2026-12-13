"""Where a sales order is on its way from the shop through head office and the
lab back to the customer. SalesOrder.status (open|partial|completed|cancelled)
keeps meaning what it always did; workflow_stage adds the steps between.

    draft -> submitted_to_ho -> sourcing -> inward_qc -> sent_to_lab
          -> outward_qc -> in_transit_to_branch -> ready_for_pickup -> delivered

An order whose goods are all on the shop's shelf skips the head office steps.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import SalesOrder
from .sync_capture import capture, txn

STAGES = ["draft", "submitted_to_ho", "sourcing", "inward_qc", "sent_to_lab",
          "outward_qc", "in_transit_to_branch", "ready_for_pickup", "delivered"]
LABELS = {"draft": "At the shop", "submitted_to_ho": "Sent to head office",
          "sourcing": "Head office is getting the goods", "inward_qc": "Goods check at head office",
          "sent_to_lab": "At the lab", "outward_qc": "Final check after the lab",
          "in_transit_to_branch": "On the way to the shop", "ready_for_pickup": "Ready for pickup",
          "delivered": "Delivered"}
SHORT = {"draft": "Shop", "submitted_to_ho": "Head office", "sourcing": "Sourcing",
         "inward_qc": "Goods check", "sent_to_lab": "Lab", "outward_qc": "Final check",
         "in_transit_to_branch": "On the way", "ready_for_pickup": "Ready", "delivered": "Delivered"}


def set_stage(session: Session, order: SalesOrder | None, stage: str, t=None,
              back: bool = False) -> None:
    """Move the order to a stage. Only forward, unless back=True (a failed
    check sends it back); a finished or cancelled order stays where it is."""
    if order is None or stage not in STAGES:
        return
    if order.status == "cancelled" or (order.workflow_stage == "delivered" and stage != "delivered"):
        return
    now_at = STAGES.index(order.workflow_stage) if order.workflow_stage in STAGES else 0
    if STAGES.index(stage) == now_at or (STAGES.index(stage) < now_at and not back):
        return
    order.workflow_stage = stage
    if t is not None:
        capture(session, order, "update", t)
    else:
        with txn() as t2:
            capture(session, order, "update", t2)


def backfill(session: Session) -> int:
    """Orders finished before stages existed are delivered."""
    rows = session.execute(select(SalesOrder).where(
        SalesOrder.status == "completed", SalesOrder.workflow_stage != "delivered")).scalars().all()
    if rows:
        with txn() as t:
            for o in rows:
                o.workflow_stage = "delivered"
                capture(session, o, "update", t)
    return len(rows)
