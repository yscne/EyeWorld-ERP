"""Clinical CRM: eye exams, recalls, contact-Rx expiry, loyalty."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Customer, Doctor, EyeExam, LoyaltyEntry, Prescription, Sale)


def _recall(exam_date: datetime, age: int | None) -> datetime:
    months = 12
    if age is not None and (age <= 16 or age >= 65):
        months = 6
    return months_after(exam_date, months)


def months_after(exam_date: datetime, months: int) -> datetime:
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
                fields: dict | None = None, patient_id: int | None = None) -> EyeExam:
    """Record an exam visit. recall_date auto-computed from customer age. The
    result is also the patient's prescription, with its own number."""
    cust = session.get(Customer, customer_id)
    when = exam_date or datetime.utcnow()
    age = None
    if cust and cust.birth_date:
        age = (when - cust.birth_date).days // 365
    data = fields or {}
    exam = EyeExam(
        customer_id=customer_id, patient_id=patient_id, shop_id=shop_id, doctor_id=doctor_id,
        optometrist_id=optometrist_id,
        exam_date=when, recall_date=_recall(when, age),
        **data,
    )
    session.add(exam)
    session.flush()
    capture_safe(session, exam)
    if any(getattr(exam, f) is not None for f in _REFRACTION):
        _prescribe(session, exam, cust)
    return exam


_REFRACTION = {"od_sphere": "right_sphere", "od_cylinder": "right_cylinder", "od_axis": "right_axis",
               "od_add": "right_add", "os_sphere": "left_sphere", "os_cylinder": "left_cylinder",
               "os_axis": "left_axis", "os_add": "left_add", "pd_distance": "pd"}


def _prescribe(session: Session, exam: EyeExam, cust: Customer | None) -> Prescription:
    from .customers import holder_patient
    from .numbering import next_prescription_no
    if exam.patient_id is None and cust:
        exam.patient_id = holder_patient(session, cust).id
    optom = session.get(Doctor, exam.optometrist_id or exam.doctor_id or 0)
    rx = Prescription(customer_id=exam.customer_id, patient_id=exam.patient_id, shop_id=exam.shop_id,
                      exam_id=exam.id, number=next_prescription_no(session), issued_on=exam.exam_date,
                      optometrist=optom.name if optom else "",
                      **{to: getattr(exam, frm) for frm, to in _REFRACTION.items()})
    session.add(rx)
    session.flush()
    capture_safe(session, rx)
    return rx


def prescription_of(session: Session, exam_id: int) -> Prescription | None:
    return session.execute(select(Prescription).where(Prescription.exam_id == exam_id)
                           .order_by(Prescription.id.desc())).scalars().first()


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
