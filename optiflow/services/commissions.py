"""Commission payouts: turn accrued commissions into money out the door.

Freelancer (external promoter) payouts go out as an expense voucher +
journal (account 6150 Commission Expense). Staff sale/purchase commissions
are normally settled inside the monthly payroll run; `pay_staff_commissions`
settles them ad-hoc the same way when needed.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Commission, Freelancer, Shop, Staff
from . import finance
from .sync_capture import capture, txn

COMMISSION_EXPENSE_ACCOUNT = "6400"  # Commissions Expense (seed COA)


def outstanding(session: Session, *, payee_type: str, payee_id: int) -> float:
    rows = session.execute(
        select(Commission).where(
            Commission.payee_type == payee_type,
            Commission.staff_id == payee_id,
            Commission.paid == False,  # noqa: E712
        )).scalars().all()
    return round(sum(c.amount for c in rows), 2)


def pay_freelancer(session: Session, *, freelancer_id: int, month: str = "",
                   pay_method: str = "cash", user_id: int = 0) -> dict:
    """Pay all unpaid promo commissions of a freelancer via an expense voucher."""
    fr = session.get(Freelancer, freelancer_id)
    if not fr:
        raise ValueError("freelancer not found")
    rows = session.execute(
        select(Commission).where(
            Commission.payee_type == "freelancer",
            Commission.staff_id == fr.id,
            Commission.paid == False,  # noqa: E712
        )).scalars().all()
    if month:
        rows = [c for c in rows if c.month == month]
    total = round(sum(c.amount for c in rows), 2)
    if total <= 0:
        raise ValueError("nothing to pay")
    shop_id = rows[0].shop_id or 1
    detail = ", ".join(sorted({c.month for c in rows}))
    exp = finance.create_expense(
        session, shop_id=shop_id, category="commissions", amount=total,
        pay_method=pay_method, vendor=fr.name,
        description=f"Incentive payout — {fr.name} ({detail})",
        user_id=user_id,
    )
    for c in rows:
        c.paid = True
    session.flush()
    return {"amount": total, "count": len(rows), "voucher": exp.number}


def pay_staff_commissions(session: Session, *, staff_id: int, month: str,
                          pay_method: str = "cash", user_id: int = 0) -> dict:
    """Ad-hoc settlement of a staff member's sale/purchase commissions."""
    st = session.get(Staff, staff_id)
    if not st:
        raise ValueError("staff not found")
    rows = session.execute(
        select(Commission).where(
            Commission.payee_type == "staff",
            Commission.staff_id == st.id,
            Commission.paid == False,  # noqa: E712
            Commission.month == month,
        )).scalars().all()
    total = round(sum(c.amount for c in rows), 2)
    if total <= 0:
        raise ValueError("nothing to pay")
    shop_id = rows[0].shop_id or 1
    kinds = ", ".join(sorted({c.kind for c in rows}))
    exp = finance.create_expense(
        session, shop_id=shop_id, category="commissions", amount=total,
        pay_method=pay_method, vendor=st.name,
        description=f"Commission payout — {st.name} ({kinds}, {month})",
        user_id=user_id,
    )
    for c in rows:
        c.paid = True
    session.flush()
    return {"amount": total, "count": len(rows), "voucher": exp.number}
