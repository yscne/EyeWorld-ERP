"""Phase 7 engines: EOSB, leave, KPIs, margins, job costing, overhead
allocation, promotions, stock counts, bank recon, tax invoices, recurring
journals, petty cash.

All functions take a real SQLAlchemy session and post real rows — no mocks.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .pricing import net_sql

from . import accounting
from .common import next_number
from .sync_capture import capture

# code constants (seeded COA)
ACC_EOSB = "2400"
ACC_EOSB_EXP = "6000"          # booked inside salaries & wages
ACC_PETTY = "1150"
ACC_INV = "1300"
ACC_COGS = "5000"


# ------------------------------------------------------------------ EOSB (7G)
def eosb_months_factor(months_worked: int) -> float:
    """Saudi labour rules: half month wage per year for first 5 years,
    full month wage per year after."""
    years = months_worked / 12.0
    if years <= 5:
        return years * 0.5
    return 2.5 + (years - 5) * 1.0


def eosb_for_staff(session: Session, staff) -> float:
    """Accrued EOSB = monthly full wage (basic+housing) * factor."""
    start = getattr(staff, "joined_on", None) or getattr(staff, "created_at", None)
    if not start:
        return 0.0
    months = max((datetime.utcnow() - start).days / 30.44, 0.0)
    wage = staff.basic_salary + staff.housing_allow
    return round(wage * eosb_months_factor(int(months)), 2)


def post_eosb_accrual(session: Session, user_id: int = 0,
                      when: datetime | None = None) -> dict:
    """Month-end accrual: expense dr / provision cr for the delta."""
    from ..models import JournalEntry, JournalLine, Staff
    rows = session.execute(select(Staff).where(Staff.active == True)).scalars().all()  # noqa: E712
    accrued = round(sum(eosb_for_staff(session, s) for s in rows), 2)
    posted = session.execute(
        select(func.coalesce(func.sum(JournalLine.credit - JournalLine.debit), 0.0))
        .select_from(JournalLine)
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .join(accounting.Account, JournalLine.account_id == accounting.Account.id)
        .where(accounting.Account.code == ACC_EOSB)
    ).scalar() or 0.0
    delta = round(accrued - float(posted), 2)
    if abs(delta) < 0.01:
        return {"posted": False, "accrued": accrued, "already_posted": round(float(posted), 2)}
    if delta > 0:
        lines = [(ACC_EOSB_EXP, delta, 0), (ACC_EOSB, 0, delta)]
    else:  # negative adjustment (staff left, paid out) — reverse
        lines = [(ACC_EOSB, -delta, 0), (ACC_EOSB_EXP, 0, -delta)]
    je = accounting.post(session, "EOSB accrual adjustment",
                         lines, source="eosb", date=when or datetime.utcnow(),
                         user_id=user_id)
    session.flush()
    return {"posted": True, "accrued": accrued, "delta": delta, "je_id": je.id}


# ----------------------------------------------------------------- leave (7G)
def ensure_balance(session: Session, staff_id: int, year: int, entitlement: float = 21.0):
    from ..models import LeaveBalance
    row = session.execute(select(LeaveBalance).where(
        LeaveBalance.staff_id == staff_id, LeaveBalance.year == year)).scalar_one_or_none()
    if not row:
        row = LeaveBalance(staff_id=staff_id, year=year, entitlement=entitlement)
        if session.info.get("only_shop"):   # a page that only reads (shop_scope): shown, not saved
            return row
        session.add(row)
        session.flush()
        capture(session, row)
    return row


def leave_taken_days(session: Session, staff_id: int, year: int) -> float:
    from ..models import LeaveRequest
    rows = session.execute(select(LeaveRequest).where(
        LeaveRequest.staff_id == staff_id,
        LeaveRequest.kind == "annual",
        LeaveRequest.status == "approved",  # noqa: E712
        LeaveRequest.start_date >= datetime(year, 1, 1),
        LeaveRequest.start_date < datetime(year + 1, 1, 1))).scalars().all()
    return sum(r.days for r in rows)


def leave_summary(session: Session, year: int | None = None) -> list[dict]:
    from ..models import LeaveBalance, Staff
    year = year or datetime.utcnow().year
    out = []
    for st in session.execute(select(Staff).where(Staff.active == True)).scalars().all():  # noqa: E712
        bal = ensure_balance(session, st.id, year)
        taken = leave_taken_days(session, st.id, year)
        out.append({"staff": st, "entitlement": bal.entitlement,
                    "taken": taken, "remaining": round(bal.entitlement - taken, 1)})
    return out


# ----------------------------------------------------------------- KPIs (7E)
def kpi_snapshot(session: Session, days: int = 30) -> dict:
    from ..models import EyeExam, Product, Sale, SaleLine, Shop, StockMove
    since = datetime.utcnow() - timedelta(days=days)
    sales = session.execute(select(Sale).where(
        Sale.created_at >= since, Sale.status == "completed")).scalars().all()  # noqa: E712
    revenue = sum(s.total for s in sales)
    exams = session.execute(select(EyeExam).where(
        EyeExam.exam_date >= since)).scalars().all()
    conversion = (len(sales) / len(exams) * 100) if exams else 0.0

    # daily trend
    trend: dict[str, float] = {}
    for s in sales:
        key = s.created_at.strftime("%Y-%m-%d")
        trend[key] = trend.get(key, 0.0) + s.total

    # top products by revenue
    top = session.execute(
        select(Product.name, func.sum(net_sql(SaleLine, discount=False)).label("rev"))
        .join(SaleLine, SaleLine.product_id == Product.id)
        .join(Sale, SaleLine.sale_id == Sale.id)
        .where(Sale.created_at >= since, Sale.status == "completed")  # noqa: E712
        .group_by(Product.name).order_by(func.sum(net_sql(SaleLine, discount=False)).desc())
        .limit(10)).all()

    # stock value aging: value by age band of last move-in
    bands = {"0-30d": 0.0, "31-90d": 0.0, "91-180d": 0.0, "180d+": 0.0}
    moves = session.execute(select(StockMove).where(StockMove.qty > 0)).scalars().all()  # noqa: E712
    latest_in: dict[tuple[int, int], datetime] = {}
    for m in moves:
        key = (m.product_id, m.shop_id)
        if key not in latest_in or m.moved_at > latest_in[key]:
            latest_in[key] = m.moved_at
    now = datetime.utcnow()
    for (pid, sid), when in latest_in.items():
        age = (now - when).days
        value = 0.0  # recompute qty x cost below
        qty_cost = session.execute(
            select(func.coalesce(func.sum(StockMove.qty * StockMove.unit_cost), 0.0))
            .where(StockMove.product_id == pid, StockMove.shop_id == sid)).scalar() or 0.0
        value = float(qty_cost)
        band = "0-30d" if age <= 30 else "31-90d" if age <= 90 else "91-180d" if age <= 180 else "180d+"
        bands[band] += value

    shops = session.execute(select(Shop)).scalars().all()
    per_shop = []
    for sh in shops:
        sv = sum(s.total for s in sales if s.shop_id == sh.id)
        if not sh.active and not sv:
            continue   # a closed shop shows only while it still has sales in the window
        per_shop.append({"shop": sh, "revenue": round(sv, 2),
                         "share": round(sv / revenue * 100, 1) if revenue else 0.0})

    return {
        "days": days,
        "revenue": round(revenue, 2),
        "orders": len(sales),
        "avg_basket": round(revenue / len(sales), 2) if sales else 0.0,
        "exams": len(exams),
        "conversion_pct": round(conversion, 1),
        "trend": sorted(trend.items()),
        "top_products": top,
        "stock_bands": {k: round(v, 2) for k, v in bands.items()},
        "per_shop": per_shop,
    }


def margin_by_brand(session: Session, since: datetime | None = None) -> list[dict]:
    from ..models import Brand, Product, Sale, SaleLine
    since = since or (datetime.utcnow() - timedelta(days=90))
    rows = session.execute(
        select(Brand.name,
               func.sum(net_sql(SaleLine, discount=False)).label("rev"),
               func.sum(SaleLine.qty * SaleLine.unit_cost).label("cost"))
        .join(Product, Product.brand_id == Brand.id)
        .join(SaleLine, SaleLine.product_id == Product.id)
        .join(Sale, SaleLine.sale_id == Sale.id)
        .where(Sale.created_at >= since, Sale.status == "completed")  # noqa: E712
        .group_by(Brand.name).order_by(func.sum(net_sql(SaleLine, discount=False)).desc())
    ).all()
    return [{"brand": b, "revenue": round(r or 0, 2), "cost": round(c or 0, 2),
             "margin_pct": round((r - c) / r * 100, 1) if r else 0.0}
            for b, r, c in rows]


def staff_productivity(session: Session, since: datetime | None = None) -> list[dict]:
    from ..models import EyeExam, Sale, Staff
    since = since or (datetime.utcnow() - timedelta(days=90))
    rows = []
    for st in session.execute(select(Staff)).scalars().all():
        sales = session.execute(select(Sale).where(
            Sale.seller_id == st.id, Sale.created_at >= since,
            Sale.status == "completed")).scalars().all()  # noqa: E712
        exams = session.execute(select(EyeExam).where(
            EyeExam.doctor_id == st.id, EyeExam.exam_date >= since)).scalars().all()
        rev = sum(s.total for s in sales)
        rows.append({"staff": st, "sales": len(sales), "revenue": round(rev, 2),
                     "exams": len(exams),
                     "avg_sale": round(rev / len(sales), 2) if sales else 0.0})
    return sorted(rows, key=lambda r: -r["revenue"])


def budget_vs_actual(session: Session, month: str) -> list[dict]:
    from ..models import Account, Budget, JournalEntry, JournalLine
    start = datetime.strptime(month, "%Y-%m")
    end = datetime(start.year + (start.month == 12), (start.month % 12) + 1, 1)
    budgets = session.execute(select(Budget).where(Budget.month == month)).scalars().all()
    out = []
    for b in budgets:
        acc = session.execute(select(Account).where(Account.code == b.account_code)).scalar_one_or_none()
        if not acc:
            continue
        actual = session.execute(
            select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0.0))
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .where(JournalLine.account_id == acc.id,
                   JournalEntry.date >= start, JournalEntry.date < end)).scalar() or 0.0
        is_expense = acc.type == "expense"
        val = float(actual) if is_expense else -float(actual)
        out.append({"account": acc, "budget": b.amount, "actual": round(val, 2),
                    "variance": round(b.amount - val, 2),
                    "pct": round(val / b.amount * 100, 1) if b.amount else None})
    return out


# ----------------------------------------------------------- promotions (7K)
def best_promotion_for(session: Session, product, shop_id: int | None) -> dict | None:
    """Best active promotion (percent or fixed) for a product in a shop."""
    from ..models import Promotion
    now = datetime.utcnow()
    qs = select(Promotion).where(
        Promotion.active == True,  # noqa: E712
        Promotion.starts_on <= now,
        (Promotion.ends_on == None) | (Promotion.ends_on >= now))  # noqa: E711
    promos = session.execute(qs).scalars().all()
    best = None
    for p in promos:
        if p.shop_id is not None and p.shop_id != shop_id:
            continue
        if p.product_id is not None and p.product_id != product.id:
            continue
        if p.brand_id is not None and product.brand_id != p.brand_id:
            continue
        if p.kind == "percent":
            off = round(product.price * (p.value / 100.0), 2)
        else:
            off = p.value
        off = min(off, product.price)
        if best is None or off > best["off"]:
            best = {"off": round(off, 2), "promo": p}
    return best


# --------------------------------------------------------- stock counts (7J)
def post_stock_count(session: Session, count, user_id: int = 0) -> dict:
    """Adjust stock to counted quantities: StockMove per variance + journal."""
    from ..models import Product, StockMove
    lines = json.loads(count.lines_json or "[]")
    total_var_value = 0.0
    with_session_moves = []
    for ln in lines:
        if ln["counted_qty"] is None:       # not counted: left as it is
            continue
        var = float(ln["counted_qty"]) - float(ln["system_qty"])
        if abs(var) < 1e-9:
            continue
        prod = session.get(Product, ln["product_id"])
        if not prod:
            continue
        move = StockMove(product_id=prod.id, shop_id=count.shop_id,
                         qty=var, unit_cost=float(ln.get("unit_cost", prod.cost)),
                         reason="adjust", ref_type="stock_count", ref_id=count.id,
                         ref_uuid=count.uuid,
                         note=f"Count {count.number}"
                              + (f", rack {count.rack}" if (count.rack or "-") != "-" else ""))
        session.add(move)
        capture(session, move)
        total_var_value += var * float(ln.get("unit_cost", prod.cost))
        with_session_moves.append(ln)
    total_var_value = round(total_var_value, 2)
    if abs(total_var_value) > 0.009:
        if total_var_value > 0:
            jl = [(ACC_INV, total_var_value, 0), ("6700", 0, total_var_value)]
        else:
            jl = [(ACC_COGS, -total_var_value, 0), (ACC_INV, 0, -total_var_value)]
        je = accounting.post(session, f"Stock count {count.number} variance",
                             jl, source="stock_count", ref_type="stock_count",
                             ref_id=count.id, ref_uuid=count.uuid,
                             shop_id=count.shop_id, user_id=user_id)
        capture(session, je, "insert")
    count.variance_value = total_var_value
    count.status = "posted"
    session.flush()
    capture(session, count, "update")
    return {"variance_value": total_var_value, "adjusted_lines": len(with_session_moves)}


def reorder_suggestions(session: Session, shop_id: int) -> list[dict]:
    """Products at/below min level with suggested qty (2x min - on hand)."""
    from ..models import Product, StockMove
    prods = session.execute(select(Product).where(
        Product.active == True)).scalars().all()  # noqa: E712
    out = []
    for p in prods:
        on_hand = float(session.execute(
            select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
                StockMove.product_id == p.id, StockMove.shop_id == shop_id)).scalar() or 0.0)
        if on_hand <= p.min_level:
            out.append({"product": p, "on_hand": on_hand,
                        "suggest": max(round(2 * p.min_level - on_hand), 1)})
    return sorted(out, key=lambda r: r["on_hand"] - r["product"].min_level)


# --------------------------------------------------- recurring journals (7C)
def post_due_recurring(session: Session, month: str, user_id: int = 0) -> list[dict]:
    """Post all active recurring templates for YYYY-MM (once per month)."""
    from ..models import RecurringJournal
    posted = []
    for rj in session.execute(select(RecurringJournal).where(
            RecurringJournal.active == True)).scalars().all():  # noqa: E712
        if rj.last_posted_month >= month:
            continue
        lines = json.loads(rj.lines_json or "[]")
        if not lines:
            continue
        je = accounting.post(
            session, rj.memo or rj.name,
            [(code, float(dr), float(cr)) for code, dr, cr in lines],
            source="recurring", ref_type="recurring_journal", ref_id=rj.id,
            ref_uuid=rj.uuid, shop_id=rj.shop_id,
            date=datetime.strptime(month, "%Y-%m"),
            user_id=user_id)
        rj.last_posted_month = month
        session.flush()
        capture(session, rj, "update")
        capture(session, je, "insert")
        posted.append({"rj": rj, "je_id": je.id})
    return posted


# ------------------------------------------------------------ bank recon (7C)
def bank_recon_candidates(session: Session, tx) -> list[dict]:
    """Payments within ±7 days and ±1.00 of the statement line."""
    from ..models import Payment
    lo = tx.tx_date - timedelta(days=7)
    hi = tx.tx_date + timedelta(days=7)
    rows = session.execute(select(Payment).where(
        Payment.created_at >= lo, Payment.created_at <= hi + timedelta(days=1),
        Payment.method.in_(["card", "transfer", "upi", "wallet"]))).scalars().all()
    out = []
    for p in rows:
        diff = abs((p.amount if tx.amount >= 0 else -p.amount) - abs(tx.amount))
        if diff <= 1.0:
            out.append({"payment": p, "diff": round(diff, 2)})
    return sorted(out, key=lambda r: r["diff"])[:10]


# ----------------------------------------------------- payroll extras (7H)
def ytd_earnings(session: Session, staff_id: int, year: int) -> dict:
    """Year-to-date earnings for one employee from posted payroll runs."""
    from ..models import PayrollRun, Payslip
    slips = session.execute(
        select(Payslip).join(PayrollRun, Payslip.run_id == PayrollRun.id)
        .where(Payslip.staff_id == staff_id,
               PayrollRun.month.like(f"{year}-%"))
        .order_by(PayrollRun.month)).scalars().all()
    return {
        "year": year,
        "months": len(slips),
        "basic": round(sum(s.basic for s in slips), 2),
        "housing": round(sum(s.housing for s in slips), 2),
        "transport": round(sum(s.transport for s in slips), 2),
        "other_allow": round(sum(s.other_allow for s in slips), 2),
        "gosi": round(sum(s.gosi for s in slips), 2),
        "deductions": round(sum(s.deductions for s in slips), 2),
        "gross": round(sum(s.gross for s in slips), 2),
        "net": round(sum(s.net for s in slips), 2),
    }
