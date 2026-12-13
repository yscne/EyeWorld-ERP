"""Moving goods through the head office warehouse in tests: a purchase order
arrives at head office, passes its goods check, and head office sends it on."""
from __future__ import annotations

from optiflow.models import PurchaseOrder, StockRequest
from optiflow.services import quality
from optiflow.services import stock_requests as req_svc


def checked_at_ho(db, req: StockRequest, user_id: int = 1) -> None:
    """The PO's goods reach head office and pass the goods check."""
    po = db.get(PurchaseOrder, req.po_id)
    if po.status in ("submitted", "partial"):
        req_svc.receive_po(db, po, user_id)
    db.flush()
    assert req.status == "at_ho", req.status
    quality.inward(db, req, passed=True, ticks=[k for k, _ in quality.inward_checks(db, req)], user_id=user_id)


def through_ho(db, req: StockRequest, user_id: int = 1, receive: bool = True) -> None:
    """...then head office sends them on and (by default) the shop receives them."""
    checked_at_ho(db, req, user_id)
    req_svc.dispatch(db, req, user_id)
    if receive:
        db.flush()
        req_svc.receive(db, req, user_id)
