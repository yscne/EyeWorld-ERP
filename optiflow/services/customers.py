"""Customer lookup and quick registration from transaction screens."""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Customer
from .sync_capture import capture, txn


def digits_of(raw: str) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


def _phone_digits():
    """Customer.phone with punctuation stripped (older rows keep + - and spaces)."""
    col = Customer.phone
    for ch in (" ", "-", "+", "(", ")"):
        col = func.replace(col, ch, "")
    return col


def search(db: Session, q: str, limit: int = 8) -> list[Customer]:
    q = (q or "").strip()
    if not q:
        return []
    conds = [Customer.name.icontains(q, autoescape=True)]
    digits = digits_of(q)
    if len(digits) >= 3:
        conds.append(_phone_digits().contains(digits))
    return list(db.execute(
        select(Customer).where(Customer.active == True, or_(*conds))  # noqa: E712
        .order_by(Customer.name).limit(limit)).scalars())


def find_or_create(db: Session, *, name: str, phone: str) -> Customer | None:
    """Customer for a typed name/phone: an existing one when the phone is already
    on file, otherwise a new record with every other detail left blank.
    Returns None when both are blank (anonymous walk-in)."""
    name = " ".join(str(name or "").split())[:120]
    digits = digits_of(phone)
    if str(phone or "").strip() and not (7 <= len(digits) <= 15):
        raise ValueError("phone looks invalid — enter 7–15 digits")
    if digits:
        existing = db.execute(select(Customer).where(_phone_digits() == digits)
                              .order_by(Customer.active.desc(), Customer.id)).scalars().first()
        if existing:
            return existing
    if not name and not digits:
        return None
    cust = Customer(name=name or f"Walk-in {digits[-4:]}", phone=digits)
    with txn() as t:
        db.add(cust)
        db.flush()
        cust.code = f"C{cust.id:05d}"
        capture(db, cust, "insert", t)
    return cust
