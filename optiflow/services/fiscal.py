"""Financial years (Apr-Mar) and year-end close.

Posting into a closed year is blocked by accounting.post via ensure_open().
close_fy() carries every account's net movement into the next year as an
OpeningBalance row (debit positive), so the new year's trial balance opens
exactly where the old one closed.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Account, FinancialYear, JournalLine, JournalEntry,
                      OpeningBalance)
from .sync_capture import capture, txn


def current_fy(session: Session) -> FinancialYear:
    """The FY covering today; created on first use (Indian Apr-Mar year)."""
    today = datetime.utcnow()
    fy = session.execute(
        select(FinancialYear).where(FinancialYear.start <= today,
                                    FinancialYear.end >= today)
        .limit(1)).scalars().first()
    if fy:
        return fy
    start_year = today.year if today.month >= 4 else today.year - 1
    return create_fy(session, start_year)


def create_fy(session: Session, start_year: int) -> FinancialYear:
    start = datetime(start_year, 4, 1)
    end = datetime(start_year + 1, 3, 31, 23, 59, 59)
    name = f"{start_year}-{str(start_year + 1)[-2:]}"
    existing = session.execute(select(FinancialYear)
                               .where(FinancialYear.name == name)
                               .limit(1)).scalars().first()
    if existing:
        return existing
    with txn() as t:
        fy = FinancialYear(name=name, start=start, end=end, status="open")
        session.add(fy)
        session.flush()
        capture(session, fy, "insert", t)
    return fy


def fy_for_date(session: Session, when: datetime) -> FinancialYear | None:
    return session.execute(
        select(FinancialYear).where(FinancialYear.start <= when,
                                    FinancialYear.end >= when)
        .limit(1)).scalars().first()


def ensure_open(session: Session, when: datetime) -> None:
    """Raise if the date falls inside a closed financial year."""
    fy = fy_for_date(session, when)
    if fy and fy.status == "closed":
        raise ValueError(
            f"FY {fy.name} is closed; cannot post into it")


def close_fy(session: Session, fy_id: int, user_id: int | None = None) -> FinancialYear:
    """Close a FY, open the next one and carry balances forward."""
    fy = session.get(FinancialYear, fy_id)
    if not fy:
        raise ValueError("financial year not found")
    if fy.status == "closed":
        raise ValueError("already closed")
    nxt = create_fy(session, fy.start.year + 1)
    if nxt.id == fy.id:
        raise ValueError("cannot close into itself")
    with txn() as t:
        # net movement per account within the closing year (includes any
        # opening balances the year itself started with)
        ob = dict(session.execute(
            select(OpeningBalance.account_id, OpeningBalance.amount)
            .where(OpeningBalance.fy_id == fy.id)).all())
        rows = session.execute(
            select(Account.id, JournalLine.account_id,
                   JournalLine.debit, JournalLine.credit)
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .join(Account, JournalLine.account_id == Account.id)
            .where(JournalEntry.date >= fy.start,
                   JournalEntry.date <= fy.end)).all()
        nets: dict[int, float] = {}
        for acc_id, _, debit, credit in rows:
            nets[acc_id] = nets.get(acc_id, 0.0) + float(debit) - float(credit)
        for acc_id, base in ob.items():
            nets[acc_id] = nets.get(acc_id, 0.0) + float(base)
        for acc_id, net in nets.items():
            if abs(net) < 0.005:
                continue
            session.add(OpeningBalance(fy_id=nxt.id, account_id=acc_id,
                                       amount=round(net, 2)))
        fy.status = "closed"
        fy.closed_at = datetime.utcnow()
        fy.closed_by = user_id
        capture(session, fy, "update", t)
    return nxt


def opening_balance_map(session: Session, fy_id: int) -> dict[int, float]:
    return dict(session.execute(
        select(OpeningBalance.account_id, OpeningBalance.amount)
        .where(OpeningBalance.fy_id == fy_id)).all())
