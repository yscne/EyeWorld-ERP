"""Clinical CRM: eye exams, recalls, contact-Rx expiry, loyalty."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Customer, EyeExam, LoyaltyEntry, Sale)


def _recall(exam_date: datetime, age: int | None) -> datetime:
    months = 12
    if age is not None and (age <= 16 or age >= 65):
        months = 6
    y, m = exam_date.year, exam_date.month + months
    while m > 12:
        m -= 12
        y += 1
    d = min(exam_date.day, 28)
    return exam_date.replace(year=y, month=m, day=d, hour=9, minute=0)


def create_exam(session: Session, *, customer_id: int, shop_id: int = 1,
                doctor_id: int | None = None,
                optometrist_id: int | None = None,
                exam_date: datetime | None = None,
                fields: dict | None = None) -> EyeExam:
    """Record an exam visit. recall_date auto-computed from customer age."""
    cust = session.get(Customer, customer_id)
    when = exam_date or datetime.utcnow()
    age = None
    if cust and cust.birth_date:
        age = (when - cust.birth_date).days // 365
    data = fields or {}
    exam = EyeExam(
        customer_id=customer_id, shop_id=shop_id, doctor_id=doctor_id,
        optometrist_id=optometrist_id,
        exam_date=when, recall_date=_recall(when, age),
        **data,
    )
    session.add(exam)
    session.flush()
    capture_safe(session, exam)
    return exam


def due_recalls(session: Session, within_days: int = 30) -> list[dict]:
    """Customers whose recall date falls inside the next `within_days`."""
    limit = datetime.utcnow() + timedelta(days=within_days)
    rows = session.execute(
        select(EyeExam).where(EyeExam.recall_date != None)  # noqa: E711
        .order_by(EyeExam.recall_date)
    ).scalars().all()
    latest: dict[int, EyeExam] = {}
    for e in rows:
        latest[e.customer_id] = e  # keeps the last (rows ordered by recall_date)
    out = []
    for cust_id, exam in latest.items():
        if exam.recall_date and exam.recall_date <= limit:
            cust = session.get(Customer, cust_id)
            out.append({"customer": cust, "exam": exam})
    out.sort(key=lambda r: r["exam"].recall_date)
    return out


def earn_loyalty(session: Session, sale: Sale, rate: int = 1) -> int:
    """1 point per 1.00 currency spent (floor). Walk-in excluded."""
    if not sale.customer_id:
        return 0
    pts = int(sale.total)
    if pts <= 0:
        return 0
    cust = session.get(Customer, sale.customer_id)
    if not cust or cust.name == "Walk-in Customer":
        return 0
    session.add(LoyaltyEntry(customer_id=cust.id, sale_id=sale.id,
                             points=pts, reason=f"Earn on {sale.number}",
                             shop_id=sale.shop_id))
    cust.loyalty_points = (cust.loyalty_points or 0) + pts
    if cust.loyalty_points >= 5000:
        cust.loyalty_tier = "platinum"
    elif cust.loyalty_points >= 1500:
        cust.loyalty_tier = "gold"
    return pts


def redeem_loyalty(session: Session, customer_id: int, points: int,
                   sale: Sale | None = None, shop_id: int = 1) -> int:
    """Redeem points at POS; refuses more than the balance."""
    cust = session.get(Customer, customer_id)
    if not cust:
        raise ValueError("customer not found")
    bal = cust.loyalty_points or 0
    use = min(points, bal)
    if use <= 0:
        return 0
    cust.loyalty_points = bal - use
    session.add(LoyaltyEntry(customer_id=cust.id,
                             sale_id=sale.id if sale else None,
                             points=-use, reason="Redeemed at POS",
                             shop_id=shop_id))
    return use


def capture_safe(session: Session, instance) -> None:
    """Best-effort sync capture (clinical tables replicate HQ<->shop)."""
    try:
        from .sync_capture import capture
        from .sync_capture import txn as _txn
        capture(session, instance, "insert", None)
    except Exception:
        pass
