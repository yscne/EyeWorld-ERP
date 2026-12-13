"""Running numbers: MRD numbers, prescription numbers and per-shop documents.

Each series counts on its own, so MAL-00002 can follow MAL-00001 whatever the
other shops did in between. A shop computer that works offline puts its shop
in the company-wide series, so two computers never give the same number.
"""
from __future__ import annotations

import re

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from .. import config
from ..models import Patient, Prescription, Shop
from .sync_capture import capture, txn

RESERVED = {"SO", "PO", "REQ", "RET", "GRN", "INV", "MRD", "PRX", "RX", "HO", "TRF"}


def next_in_series(session: Session, column, prefix: str, width: int = 5) -> str:
    """The number after the highest one that starts with the prefix."""
    session.flush()
    top = session.execute(select(func.max(cast(func.substr(column, len(prefix) + 1), Integer)))
                          .where(func.substr(column, 1, len(prefix)) == prefix)).scalar() or 0
    return f"{prefix}{top + 1:0{width}d}"


def _company_prefix(kind: str) -> str:
    if not config.is_shop():
        return f"{kind}-"
    from .node import node_number
    return f"{kind}-S{node_number()}-"


def next_mrd(session: Session) -> str:
    return next_in_series(session, Patient.mrd_no, _company_prefix("MRD"), 6)


def next_prescription_no(session: Session) -> str:
    return next_in_series(session, Prescription.number, _company_prefix("PRX"), 6)


# ------------------------------------------------------------ shop prefixes
def _words(name: str) -> list[str]:
    return re.findall(r"[A-Z0-9]+", (name or "").upper())


def suggest_prefix(session: Session, name: str, shop_id: int | None = None) -> str:
    """Short code from a shop's name: "OptiFlow Mall" becomes MAL. Words that
    another shop's name has too (the company's own name) say nothing and are skipped;
    the code gets longer until no other shop has it."""
    others = [s for s in session.execute(select(Shop)).scalars() if s.id != shop_id]
    taken = {(s.order_prefix or "").upper() for s in others} | RESERVED
    words = _words(name)
    shared = {w for s in others for w in _words(s.name)}
    own = [w for w in words if w not in shared and not w[0].isdigit() and len(w) > 1] or words or ["SHOP"]
    base = own[0]
    for n in range(3, 7):
        if base[:n] not in taken:
            return base[:n]
    n = 2
    while f"{base[:3]}{n}" in taken:
        n += 1
    return f"{base[:3]}{n}"


def check_prefix(session: Session, raw: str, shop_id: int | None) -> str:
    code = str(raw or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", code):
        raise ValueError("the order ID start needs 2 to 6 letters or digits, beginning with a letter")
    if code in RESERVED:
        raise ValueError(f"{code} is already used for other documents — pick another order ID start")
    for s in session.execute(select(Shop)).scalars():
        if s.id != shop_id and (s.order_prefix or "").upper() == code:
            raise ValueError(f"{s.name} already uses {code} — pick another order ID start")
    return code


def shop_prefix(session: Session, shop_id: int | None) -> str:
    """The start of a shop's order IDs, set from its name the first time."""
    shop = session.get(Shop, shop_id) if shop_id else None
    if shop is None:
        return "ORD"
    if not shop.order_prefix:
        with txn() as t:
            shop.order_prefix = suggest_prefix(session, shop.name, shop.id)
            session.flush()
            capture(session, shop, "update", t)
    return shop.order_prefix


def next_reference(session: Session, shop_id: int) -> str:
    """The number head office gives a branch to follow what was ordered or
    sent for it, e.g. HO-MAL-00007."""
    from ..models import PurchaseOrder, StockRequest
    prefix = f"HO-{shop_prefix(session, shop_id)}-"
    if config.is_shop():                 # the shop's own computer has its own series
        prefix += "S"
    return max(next_in_series(session, StockRequest.ref_no, prefix),
               next_in_series(session, PurchaseOrder.ref_no, prefix), key=lambda n: int(n[len(prefix):]))


# ------------------------------------------------------------ first start
def backfill(session: Session) -> int:
    """Numbers for shops, patients and prescriptions from before they had one."""
    from ..models import Customer
    from .customers import WALK_IN, holder_patient
    n = 0
    for shop in session.execute(select(Shop).where(Shop.order_prefix == "").order_by(Shop.id)).scalars().all():
        shop_prefix(session, shop.id)
        n += 1
    with txn() as t:
        for p in session.execute(select(Patient).where(Patient.mrd_no == "").order_by(Patient.id)).scalars().all():
            p.mrd_no = next_mrd(session)
            session.flush()
            capture(session, p, "update", t)
            n += 1
        # a customer without a patient row is a patient too
        holders = select(Patient.customer_id).where(Patient.relation == "self", Patient.active == True)  # noqa: E712
        for c in session.execute(select(Customer).where(Customer.id.not_in(holders))
                                 .order_by(Customer.id)).scalars().all():
            if (c.name or "").strip().lower() not in WALK_IN and (c.name or "").strip():
                holder_patient(session, c)
                n += 1
        for rx in session.execute(select(Prescription).where(Prescription.number == "")
                                  .order_by(Prescription.id)).scalars().all():
            rx.number = next_prescription_no(session)
            session.flush()
            capture(session, rx, "update", t)
            n += 1
        # goods already on their way get a reference the shop can ask about
        from ..models import PurchaseOrder, StockRequest
        for req in session.execute(select(StockRequest).where(
                StockRequest.ref_no == "", StockRequest.status.in_(("sent", "ordered")))
                .order_by(StockRequest.id)).scalars().all():
            req.ref_no = next_reference(session, req.shop_id)
            capture(session, req, "update", t)
            po = session.get(PurchaseOrder, req.po_id) if req.po_id else None
            if po and po.status != "cancelled":
                po.ref_no = req.ref_no
                capture(session, po, "update", t)
            n += 1
    return n
