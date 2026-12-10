"""Finance operations: expense vouchers, petty cash, payroll.

Every expense posts a proper journal:
    expense account dr / payment account cr   (+ input VAT recovery line)
Petty-cash spends hit the petty fund (1150) instead of cash/bank.
Payroll posts: salaries+GOSI-employer dr / GOSI payable cr / net -> accrued salaries.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Account, Expense, JournalLine, PayrollRun, PettyCashTxn,
                      Payslip, Staff, TaxRate)
from . import accounting
from .sync_capture import capture, txn


def next_number(session: Session, model, prefix: str) -> str:
    """Compact numbering (EXP00042 style) via the shared counter in common."""
    from .common import next_number as _shared
    return _shared(session, model, prefix, sep="", width=5)


ACCOUNT_HINTS = {
    "rent": "6100", "electricity": "6110", "water": "6120",
    "internet": "6130", "petty": "6700", "welfare": "6250",
    "transport": "6450", "marketing": "6500", "courier": "6550",
    "repairs": "6650", "bank": "6670", "misc": "6700", "insurance": "6800",
    "professional": "6600", "lab": "5100", "commissions": "6400",
}
PAY_ACCOUNTS = {"cash": "1100", "card": "1110", "upi": "1110", "wallet": "1110", "bank": "1120", "petty": "1150"}
CREDIT_ACCOUNT = "2110"   # accrued expenses when paid on credit


def create_expense(
    session: Session, *, shop_id: int, category: str, amount: float,
    pay_method: str = "cash", vendor: str = "", description: str = "",
    spent_on: datetime | None = None, user_id: int = 0,
    cost_center_id: int | None = None, cost_element_id: int | None = None,
    vat_rate: float = 0.0, petty: PettyCashTxn | None = None,
) -> Expense:
    """Record an expense voucher and post its journal entry.

    vat_rate: fraction of the *net* amount that is recoverable input VAT
    (e.g. 0.15). The net goes to the expense account, the VAT to 1450.
    """
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("amount must be positive")
    exp_acc = accounting.account_by_code(
        session, ACCOUNT_HINTS.get(category, "6700"))
    vat = round(amount * vat_rate / (1.0 + vat_rate), 2) if vat_rate and vat_rate > 0 else 0.0
    net = round(amount - vat, 2)
    voucher = Expense(
        number=next_number(session, Expense, "EXP"),
        shop_id=shop_id, category=category, account_id=exp_acc.id,
        pay_method=pay_method, amount=amount, tax_amount=vat,
        vendor=vendor, description=description,
        spent_on=spent_on or datetime.utcnow(),
        cost_center_id=cost_center_id, cost_element_id=cost_element_id,
        petty_txn_id=petty.id if petty else None,
        created_by=user_id,
    )
    session.add(voucher)
    session.flush()

    lines: list[tuple] = [(exp_acc.code, net, 0, cost_center_id, cost_element_id)]
    if vat > 0:
        lines.append(("1450", vat, 0, None, None))
    if pay_method == "credit":
        lines.append((CREDIT_ACCOUNT, 0, amount))
    else:
        pay_acc = accounting.account_by_code(
            session, PAY_ACCOUNTS.get(pay_method, "1100"))
        lines.append((pay_acc.code, 0, amount))
    je = accounting.post(
        session, f"Expense {voucher.number} — {category}"
        + (f" ({vendor})" if vendor else ""),
        lines, source="expense", ref_type="expense", ref_id=voucher.id,
        ref_uuid=voucher.uuid, shop_id=shop_id, date=voucher.spent_on,
        user_id=user_id,
    )
    capture(session, voucher, "insert")
    return voucher


def petty_spend(
    session: Session, *, shop_id: int, category: str, amount: float,
    note: str = "", handled_by: str = "", spent_on: datetime | None = None,
    user_id: int = 0, cost_center_id: int | None = None,
    cost_element_id: int | None = None, vat_rate: float = 0.0,
) -> tuple[PettyCashTxn, Expense]:
    """Petty-cash disbursement: fund out + expense voucher posted against 1150."""
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("amount must be positive")
    with txn() as t:
        out = PettyCashTxn(
            shop_id=shop_id, direction="out", amount=amount,
            category=category, note=note, handled_by=handled_by,
            created_at=spent_on or datetime.utcnow(),
        )
        session.add(out)
        session.flush()
        voucher = create_expense(
            session, shop_id=shop_id, category=category or "petty",
            amount=amount, pay_method="petty", vendor="",
            description=note or f"Petty cash — {category}",
            spent_on=spent_on, user_id=user_id,
            cost_center_id=cost_center_id, cost_element_id=cost_element_id,
            vat_rate=vat_rate, petty=out,
        )
        out.expense_id = voucher.id
        session.flush()
        capture(session, out, "insert", t)
    return out, voucher


def petty_topup(
    session: Session, *, shop_id: int, amount: float, note: str = "",
    handled_by: str = "", user_id: int = 0,
    when: datetime | None = None,
) -> PettyCashTxn:
    """Replenish the imprest fund from the bank: bank cr / petty cash dr."""
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("amount must be positive")
    with txn() as t:
        topup = PettyCashTxn(
            shop_id=shop_id, direction="in", amount=amount,
            category="topup", note=note or "Fund replenishment",
            handled_by=handled_by, created_at=when or datetime.utcnow(),
        )
        session.add(topup)
        session.flush()
        accounting.post(
            session, f"Petty cash top-up {topup.id} — {note or 'replenishment'}",
            [("1150", amount, 0), ("1110", 0, amount)],
            source="petty", ref_type="petty_topup", ref_id=topup.id,
            shop_id=shop_id, user_id=user_id, date=topup.created_at,
        )
        capture(session, topup, "insert", t)
    return topup


def petty_balance(session: Session, shop_id: int | None = None) -> float:
    q = session.query(
        PettyCashTxn.direction, PettyCashTxn.amount)
    if shop_id:
        q = q.filter(PettyCashTxn.shop_id == shop_id)
    bal = 0.0
    for direction, amount in q.all():
        bal += amount if direction == "in" else -amount
    return round(bal, 2)


# ------------------------------------------------------------------ payroll
def run_payroll(
    session: Session, *, month: str, shop_id: int | None = None,
    user_id: int = 0, post: bool = True, when: datetime | None = None,
) -> PayrollRun:
    """Generate payslips for all active staff (optionally one shop) for a
    YYYY-MM month and post the payroll journal.

    Journal: 6000 salaries+allowances dr / 6050 GOSI employer dr
             / 2250 GOSI payable cr (employee+employer) / 2300 net cr.
    Staff advances are recovered: reduce 1250 and add to net paid? We keep it
    simple: advance recovery reduces net and debits 2300 less — handled by
    including advance_balance in deductions and crediting 1250.
    """
    existing_run = session.execute(select(PayrollRun).where(
        PayrollRun.month == month, PayrollRun.shop_id == (shop_id or 0)
    )).scalars().first()
    if existing_run:
        raise ValueError(f"payroll already run for {month} ({existing_run.number})")
    q = session.execute(select(Staff).where(Staff.active == True)).scalars().all()  # noqa: E712
    staff_rows = [s for s in q if shop_id is None or s.shop_id == shop_id]
    if not staff_rows:
        raise ValueError("no active staff found for this scope")

    run = PayrollRun(
        number=next_number(session, PayrollRun, "PAY"),
        month=month, shop_id=shop_id or 0, status="draft",
    )
    session.add(run)
    session.flush()

    gross_total = ded_total = net_total = 0.0
    gosi_employee_total = gosi_employer_total = 0.0
    advance_total = 0.0
    cc_map: dict[int, int | None] = {}
    for st in staff_rows:
        gross = st.basic_salary + st.housing_allow + st.transport_allow + st.other_allow
        gosi_emp = round(gross * st.gosi_rate, 2)          # employee share
        gosi_er = round(st.basic_salary * 0.115, 2)        # employer share (basic)
        advance = min(st.advance_balance, max(gross - gosi_emp, 0.0))
        net = round(gross - gosi_emp - advance, 2)
        slip = Payslip(
            run_id=run.id, staff_id=st.id, shop_id=st.shop_id,
            basic=st.basic_salary, housing=st.housing_allow,
            transport=st.transport_allow, other_allow=st.other_allow,
            deductions=round(gosi_emp + advance, 2), gosi=gosi_emp,
            gross=round(gross, 2), net=net,
        )
        session.add(slip)
        if st.advance_balance > 0:
            st.advance_balance = round(st.advance_balance - advance, 2)
        gross_total += gross
        gosi_employee_total += gosi_emp
        gosi_employer_total += gosi_er
        advance_total += advance
        net_total += net

    run.gross_total = round(gross_total, 2)
    run.deduction_total = round(gosi_employee_total + advance_total, 2)
    run.net_total = round(net_total, 2)

    if post:
        # expense is recognized at gross (employee cost) + employer GOSI
        lines = [
            ("6000", round(gross_total, 2), 0),
            ("6050", round(gosi_employer_total, 2), 0),
            ("2250", 0, round(gosi_employee_total + gosi_employer_total, 2)),
        ]
        if advance_total > 0:
            lines.append(("1250", 0, round(advance_total, 2)))  # advance recovered
        lines.append(("2300", 0, round(net_total, 2)))
        je = accounting.post(
            session, f"Payroll {run.number} — {month}"
            + (f" shop {shop_id}" if shop_id else " (all shops)"),
            lines, source="payroll", ref_type="payroll_run", ref_id=run.id,
            ref_uuid=run.uuid, shop_id=shop_id or None,
            date=when or datetime.utcnow(), user_id=user_id,
        )
        run.posted_je_id = je.id
        run.status = "posted"
    session.flush()
    capture(session, run, "insert")
    return run


def payslip_rows(session: Session, run_id: int) -> list[dict]:
    rows = session.execute(
        select(Payslip, Staff).join(Staff, Payslip.staff_id == Staff.id)
        .where(Payslip.run_id == run_id).order_by(Staff.emp_no)
    ).all()
    return [{
        "slip": p, "staff": st,
        "gross": p.gross, "gosi": p.gosi, "net": p.net,
    } for p, st in rows]


# ------------------------------------------------------------------ VAT return
def vat_return(session: Session, since: datetime, until: datetime) -> dict:
    """Output VAT (sales) minus input VAT (purchases + expenses) for a period.

    Output VAT lives in 2200 (credit balance), recoverable input VAT in 1450
    (debit balance). GRN and expense postings already split VAT into 1450.
    """
    from ..models import Account as A
    from ..models import JournalEntry, JournalLine

    from sqlalchemy import func

    def _sum(code: str, debit_expr, credit_expr) -> float:
        return float(session.execute(
            select(func.coalesce(func.sum(debit_expr - credit_expr), 0.0))
            .select_from(JournalLine)
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .join(A, JournalLine.account_id == A.id)
            .where(A.code == code,
                   JournalEntry.date >= since, JournalEntry.date < until)
        ).scalar() or 0.0)

    output = _sum("2200", JournalLine.credit, JournalLine.debit)
    inp = _sum("1450", JournalLine.debit, JournalLine.credit)
    net = round(output - inp, 2)
    return {
        "since": since, "until": until,
        "output_vat": round(output, 2),
        "input_vat": round(inp, 2),
        "net_payable": net,
        "status": "payable" if net > 0 else ("refund" if net < 0 else "nil"),
    }
