"""Shop provisioning: add branches at runtime (HQ), auto-creating the matching
cost center, sync token and default staff so a new shop is immediately usable.

Complexity notes (why this lives in one place):
- every shop needs a cost center CC-SH{n} under Retail Operations or expense
  dimensioning and branch P&L break down incorrectly;
- every shop needs a unique code SH{n} (used in sale numbering and sync);
- every shop needs its own sync token for the shop node's config-shop.yaml;
- staff/user rows reference shop_id, so defaults are seeded here too.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import CostCenter, Shop, Staff, User
from .sync_capture import capture, txn


def may_manage(user) -> bool:
    """Adds shops and changes their details: the administrator and head office.
    Sync tokens, which connect a shop's own computer, stay with the administrator."""
    from . import access
    return user.role == "admin" or (user.role == "head_office" and not user.shop_id
                                    and access.allowed(user.role, "/shops"))


def next_shop_code(session: Session) -> str:
    n = (session.execute(select(func.count(Shop.id)).where(Shop.code.like("SH%"))).scalar() or 0) + 1
    while True:
        code = f"SH{n:02d}"
        if not session.execute(select(Shop.id).where(Shop.code == code)).scalar_one_or_none():
            return code
        n += 1


def ensure_shop(session: Session, *, name: str, code: str = "", address: str = "",
                phone: str = "", manager_name: str = "", is_franchise: bool = False,
                supply_rate: float = 0.0) -> Shop:
    """Create a shop + its cost center (+ optional manager staff row).
    Idempotent on code."""
    if code:
        existing = session.execute(select(Shop).where(Shop.code == code)).scalar_one_or_none()
        if existing:
            return existing
    shop = Shop(code=code or next_shop_code(session), name=name,
                address=address or "", phone=phone or "",
                is_franchise=is_franchise, supply_rate=supply_rate)
    with txn() as t:
        session.add(shop)
        session.flush()
        # cost center under Retail Operations (parent resolved by code)
        cc_retail = session.execute(
            select(CostCenter).where(CostCenter.code == "CC-RT")).scalar_one_or_none()
        cc = CostCenter(
            code=f"CC-{shop.code}", name=f"{shop.code} — {name}",
            parent_id=cc_retail.id if cc_retail else None,
            center_type="revenue",
        )
        session.add(cc)
        if manager_name:
            session.add(Staff(name=manager_name, role="manager", shop_id=shop.id,
                              commission_rate=0.0))
        capture(session, shop, "insert", t)
    session.commit()
    return shop
