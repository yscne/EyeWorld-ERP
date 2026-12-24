"""Accounting: GL, journal posting, TB, P&L, BS, AP/AR."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Account, JournalEntry, JournalLine, Payable, Receivable,
                      PurchaseInvoice, Shop, Supplier, Customer, GRN, Sale)
from ..services import accounting
from ..services import report_io
from ..web import render, redirect, bind, parse_date, require_shop

router = APIRouter()


def _shop_list(db: Session):
    return db.execute(select(Shop).order_by(Shop.id)).scalars().all()


@router.get("/accounting")
def gl(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    entries = db.execute(select(JournalEntry).order_by(JournalEntry.id.desc()).limit(100)).scalars().all()
    lines_by_entry: dict[int, list] = {}
    for e in entries:
        lines_by_entry[e.id] = db.execute(
            select(JournalLine).where(JournalLine.entry_id == e.id)
        ).scalars().all()
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}
    return render(request, "gl.html", {"user": user, "entries": entries,
                                       "lines_by_entry": lines_by_entry, "accs": accs,
                                       "page_title": "General Ledger"})


@router.get("/accounting/journal")
def journal_form(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    accs = db.execute(select(Account).where(Account.active == True).order_by(Account.code)).scalars().all()  # noqa: E712
    from ..models import CostCenter, CostElement
    centers = db.execute(select(CostCenter).where(CostCenter.active == True).order_by(CostCenter.code)).scalars().all()  # noqa: E712
    elements = db.execute(select(CostElement).where(CostElement.active == True).order_by(CostElement.code)).scalars().all()  # noqa: E712
    return render(request, "journal_new.html", {"user": user, "accounts": accs,
                                                "centers": centers, "elements": elements,
                                                "page_title": "Manual Journal"})


@router.post("/accounting/journal")
async def journal_post(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    form = await request.form()
    codes = form.getlist("account")
    debits = [float(x or 0) for x in form.getlist("debit")]
    credits = [float(x or 0) for x in form.getlist("credit")]
    lines = [(c, d, cr) for c, d, cr in zip(codes, debits, credits) if c and (d or cr)]
    if len(lines) < 2:
        raise HTTPException(400, "need at least two lines")
    cc = form.get("cost_center_id") or None
    ce = form.get("cost_element_id") or None
    try:
        accounting.post(db, form.get("memo", "Manual entry"), lines,
                        source="manual", user_id=user.id,
                        cost_center_id=int(cc) if cc else None,
                        cost_element_id=int(ce) if ce else None)
        db.commit()
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return redirect("/accounting")


# ------------------------------------------------------------- costing
@router.get("/accounting/costing")
def costing_page(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    since, until, from_str, to_str = _period(request)
    data = accounting.cost_analysis(db, since=since, until=until)
    return render(request, "costing.html", {
        "user": user, "data": data,
        "from_str": from_str, "to_str": to_str,
        "page_title": "Cost Control",
    })


# --------------------------------------------------- cost centers/elements
@router.get("/accounting/cost-centers")
def cost_centers_page(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..models import CostCenter, CostElement
    centers = db.execute(select(CostCenter).order_by(CostCenter.code)).scalars().all()
    elements = db.execute(select(CostElement).order_by(CostElement.code)).scalars().all()
    return render(request, "cost_centers.html", {
        "user": user, "centers": centers, "elements": elements,
        "page_title": "Cost Centers & Elements",
    })


@router.post("/accounting/cost-centers")
async def cost_center_create(request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..models import CostCenter
    form = await request.form()
    code = (form.get("code") or "").strip()
    name = (form.get("name") or "").strip()
    if not code or not name:
        raise HTTPException(400, "code and name required")
    parent = form.get("parent_id") or None
    db.add(CostCenter(code=code, name=name,
                      parent_id=int(parent) if parent else None,
                      center_type=form.get("center_type", "revenue")))
    db.commit()
    return redirect("/accounting/cost-centers")


@router.post("/accounting/cost-elements")
async def cost_element_create(request: Request, user=Depends(auth.require_user),
                              db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..models import CostElement
    form = await request.form()
    code = (form.get("code") or "").strip()
    name = (form.get("name") or "").strip()
    if not code or not name:
        raise HTTPException(400, "code and name required")
    parent = form.get("parent_id") or None
    db.add(CostElement(code=code, name=name,
                       parent_id=int(parent) if parent else None,
                       expense_kind=form.get("expense_kind", "indirect"),
                       allocation_basis=form.get("allocation_basis", "revenue")))
    db.commit()
    return redirect("/accounting/cost-centers")


# ---------------------------------------------------------------- budget
@router.get("/accounting/budgets")
def budgets_page(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..models import BudgetLine, CostCenter
    centers = db.execute(select(CostCenter).where(CostCenter.active == True)  # noqa: E712
                         .order_by(CostCenter.code)).scalars().all()
    accs = db.execute(select(Account).where(Account.type == "expense")
                      .order_by(Account.code)).scalars().all()
    rows = db.execute(select(BudgetLine).order_by(BudgetLine.month)).scalars().all()
    cc_map = {c.id: c for c in centers}
    acc_map = {a.id: a for a in db.execute(select(Account)).scalars()}
    return render(request, "budgets.html", {
        "user": user, "centers": centers, "accounts": accs, "rows": rows,
        "cc_map": cc_map, "acc_map": acc_map,
        "page_title": "Budgets",
    })


@router.post("/accounting/budgets")
async def budget_create(request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..models import BudgetLine
    form = await request.form()
    cc = int(form.get("cost_center_id", 0) or 0)
    acc = int(form.get("account_id", 0) or 0)
    month = form.get("month", "")
    amount = float(form.get("amount", 0) or 0)
    if not cc or not acc or not month:
        raise HTTPException(400, "center, account and month required")
    existing = db.execute(
        select(BudgetLine).where(BudgetLine.cost_center_id == cc,
                                 BudgetLine.account_id == acc,
                                 BudgetLine.month == month)
    ).scalar_one_or_none()
    if existing:
        existing.amount = amount
    else:
        db.add(BudgetLine(cost_center_id=cc, account_id=acc, month=month,
                          amount=amount))
    db.commit()
    return redirect("/accounting/budgets")


def _period(request: Request) -> tuple[datetime | None, datetime | None, str, str]:
    """Parse ?from=&to= (YYYY-MM-DD). Returns (since, until, from_s, to_s)."""
    from_s = request.query_params.get("from", "")
    to_s = request.query_params.get("to", "")
    since = until = None
    try:
        if from_s:
            since = parse_date(from_s)
        if to_s:
            until = parse_date(to_s) + timedelta(days=1)
    except ValueError:
        since = until = None
    return since, until, from_s, to_s


@router.get("/accounting/trial-balance")
def trial_balance(request: Request, shop: int = 0, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    rows = accounting.trial_balance(db, shop_id=shop or None, since=since, until=until)
    tot_d = sum(r["debit"] for r in rows)
    tot_c = sum(r["credit"] for r in rows)
    return render(request, "trial_balance.html", {"user": user, "rows": rows,
                                                  "tot_d": tot_d, "tot_c": tot_c,
                                                  "shops": _shop_list(db), "shop_sel": shop,
                                                  "from_s": from_s, "to_s": to_s,
                                                  "page_title": "Trial Balance"})


@router.get("/accounting/pnl")
def pnl_view(request: Request, shop: int = 0, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    data = accounting.pnl(db, shop_id=shop or None, since=since, until=until)
    branches = accounting.branch_pnl(db, since=since, until=until) if not shop else []
    return render(request, "pnl.html", {"user": user, "d": data,
                                        "branches": branches,
                                        "shops": _shop_list(db), "shop_sel": shop,
                                        "from_s": from_s, "to_s": to_s,
                                        "page_title": "Profit & Loss"})


@router.get("/accounting/balance-sheet")
def bs_view(request: Request, shop: int = 0, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    data = accounting.balance_sheet(db, shop_id=shop or None, since=since, until=until)
    return render(request, "balance_sheet.html", {"user": user, "d": data,
                                                  "shops": _shop_list(db), "shop_sel": shop,
                                                  "from_s": from_s, "to_s": to_s,
                                                  "page_title": "Balance Sheet"})


def _payable_shop(db: Session, pay: Payable) -> int | None:
    """Shop of the bill or goods receipt behind a payable."""
    doc = (db.get(PurchaseInvoice, pay.invoice_id) if pay.invoice_id else None) \
        or (db.get(GRN, pay.grn_id) if pay.grn_id else None)
    return doc.shop_id if doc else None


def _receivable_shop(db: Session, rec: Receivable) -> int | None:
    sale = db.get(Sale, rec.sale_id) if rec.sale_id else None
    return sale.shop_id if sale else None


@router.get("/accounting/payables")
def payables(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Payable).order_by(Payable.id.desc())).scalars().all()
    sups = {s.id: s for s in db.execute(select(Supplier)).scalars()}
    return render(request, "payables.html", {"user": user, "rows": rows, "sups": sups,
                                             "all_shops": {s.id: s for s in _shop_list(db)},
                                             "shop_of": {p.id: _payable_shop(db, p) for p in rows},
                                             "to_ho": _owed_to_ho(db, user),
                                             "may_record": auth.has_perm(user, "transfers") and not user.shop_id,
                                             "page_title": "Payables (AP)"})


def _owed_to_ho(db: Session, user) -> list[dict]:
    """What each shop owes head office for the stock it received (account
    2160): charged, paid, still owed, and the latest parcels. A shop login
    sees its own shop only."""
    from ..services import node, shop_supply
    bal = shop_supply.balances(db)
    stmt = select(Shop).where(Shop.is_head_office == False).order_by(Shop.code)  # noqa: E712
    if user.shop_id:
        stmt = stmt.where(Shop.id == user.shop_id)
    elif node.is_shop():
        stmt = stmt.where(Shop.id == node.node_number())
    out = []
    for s in db.execute(stmt).scalars():
        b = bal.get(s.id)
        if not b:
            continue
        st = shop_supply.statement(db, s.id)
        out.append({"shop": s, "b": b, "recent": st["rows"][:8], "more": max(len(st["rows"]) - 8, 0) + st["hidden"]})
    return out


@router.post("/accounting/payables/{pid}/pay")
async def pay_payable(pid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    form = await request.form()
    pay = db.get(Payable, pid)
    if not pay:
        raise HTTPException(404)
    shop_id = _payable_shop(db, pay)
    require_shop(user, shop_id)
    amount = float(form.get("amount", 0) or 0)
    if amount > 0:
        pay.paid = round(pay.paid + amount, 2)
        pay.status = "paid" if pay.paid >= pay.amount - 1e-6 else "partial"
        accounting.post(db, f"Supplier payment {pay.number}",
                        [("2100", amount, 0), ("1110", 0, amount)],
                        source="payment", ref_type="payable", ref_id=pay.id,
                        shop_id=shop_id, user_id=user.id)
        db.commit()
    return redirect("/accounting/payables")


@router.get("/accounting/receivables")
def receivables(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Receivable).order_by(Receivable.id.desc())).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "receivables.html", {"user": user, "rows": rows, "custs": custs,
                                                "all_shops": {s.id: s for s in _shop_list(db)},
                                                "shop_of": {r.id: _receivable_shop(db, r) for r in rows},
                                                "page_title": "Receivables (AR)"})


@router.post("/accounting/receivables/{rid}/pay")
async def pay_receivable(rid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    form = await request.form()
    rec = db.get(Receivable, rid)
    if not rec:
        raise HTTPException(404)
    shop_id = _receivable_shop(db, rec)
    require_shop(user, shop_id)
    amount = float(form.get("amount", 0) or 0)
    if amount > 0:
        rec.paid = round(rec.paid + amount, 2)
        rec.status = "paid" if rec.paid >= rec.amount - 1e-6 else "partial"
        from ..models import Sale
        sale = db.get(Sale, rec.sale_id) if rec.sale_id else None
        accounting.post(db, f"Customer receipt {rec.number}",
                        [("1100", amount, 0), ("1200", 0, amount)],
                        source="payment", ref_type="receivable", ref_id=rec.id,
                        shop_id=shop_id, user_id=user.id,
                        needs_shift=not (sale and sale.order_id))
        db.commit()
    return redirect("/accounting/receivables")


# ------------------------------------------------------------- fiscal years
@router.get("/accounting/financial-years")
def financial_years_page(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    from ..models import Account, FinancialYear
    from ..services import fiscal
    fiscal.current_fy(db)
    db.commit()
    fys = db.execute(select(FinancialYear)
                     .order_by(FinancialYear.start.desc())).scalars().all()
    accounts = db.execute(select(Account).order_by(Account.code)).scalars().all()
    try:
        selected = int(request.query_params.get("fy") or 0) or (fys[0].id if fys else 0)
    except ValueError:
        selected = fys[0].id if fys else 0
    ob_map = fiscal.opening_balance_map(db, selected) if selected else {}
    return render(request, "financial_years.html", {
        "user": user, "fys": fys, "accounts": accounts,
        "selected": selected, "ob_map": ob_map,
        "page_title": "Financial Years"})


@router.post("/accounting/financial-years")
async def financial_years_action(request: Request, user=Depends(auth.require_user),
                                 db: Session = Depends(get_main_session)):
    """Opening balance save (ob_<code>=amount) or close-year."""
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    from ..models import Account, FinancialYear, OpeningBalance
    from ..services import fiscal
    form = await request.form()
    action = form.get("action", "")
    try:
        fy_id = int(form.get("fy_id") or 0)
    except ValueError:
        fy_id = 0
    fy = db.get(FinancialYear, fy_id) if fy_id else None
    if not fy:
        raise HTTPException(404)
    if action == "close":
        try:
            fiscal.close_fy(db, fy.id, user_id=user.id)
            db.commit()
        except ValueError as e:
            raise HTTPException(409, str(e))
        return redirect("/accounting/financial-years")
    if action == "openings":
        if fy.status == "closed":
            raise HTTPException(409, "year closed; balances cannot change")
        for ob in db.execute(select(OpeningBalance)
                             .where(OpeningBalance.fy_id == fy.id)).scalars().all():
            db.delete(ob)
        for key, val in form.items():
            if not key.startswith("ob_"):
                continue
            code = key[3:]
            try:
                amt = float(val or 0)
            except ValueError:
                amt = 0.0
            if abs(amt) < 0.005:
                continue
            acc = db.execute(select(Account).where(Account.code == code)
                             .limit(1)).scalars().first()
            if acc:
                db.add(OpeningBalance(fy_id=fy.id, account_id=acc.id,
                                      amount=round(amt, 2)))
        db.commit()
        return redirect(f"/accounting/financial-years?fy={fy.id}")
    raise HTTPException(400, "unknown action")


# ------------------------------------------------------------- day book
def _require_acct(user):
    if not auth.has_perm(user, "accounting"):
        raise HTTPException(403)


def _parse_date(raw: str | None, default: datetime) -> datetime:
    try:
        # parse_date returns its default (not an error) for a blank value
        return parse_date(raw, default)
    except (TypeError, ValueError):
        return default


@router.get("/accounting/day-book")
def day_book(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session)):
    _require_acct(user)
    day = _parse_date(request.query_params.get("date"), datetime.utcnow())
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    entries = db.execute(
        select(JournalEntry)
        .where(JournalEntry.date >= start, JournalEntry.date < end)
        .order_by(JournalEntry.date, JournalEntry.id)).scalars().all()
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}
    doc = {}
    rows, tot_dr, tot_cr = [], 0.0, 0.0
    for e in entries:
        lines = db.execute(select(JournalLine)
                           .where(JournalLine.entry_id == e.id)
                           .order_by(JournalLine.id)).scalars().all()
        dr = sum(l.debit for l in lines)
        cr = sum(l.credit for l in lines)
        tot_dr += dr
        tot_cr += cr
        rows.append({"entry": e, "lines": lines, "dr": dr, "cr": cr})
    return render(request, "day_book.html", {
        "user": user, "day": start, "rows": rows, "accs": accs,
        "doc": doc, "tot_dr": tot_dr, "tot_cr": tot_cr,
        "page_title": "Day Book"})


# ------------------------------------------------------------- cash book
def _cash_book_period(request: Request) -> tuple[datetime, datetime]:
    """(first day, last day) of the requested period, both inclusive."""
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    start = _parse_date(request.query_params.get("from"), today - timedelta(days=29))
    last = _parse_date(request.query_params.get("to"), today)
    return (last, start) if last < start else (start, last)


@router.get("/accounting/cash-book")
def cash_book(request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session)):
    _require_acct(user)
    start, last = _cash_book_period(request)
    end = last + timedelta(days=1)  # exclusive bound: the "To" day is included

    cash = db.execute(select(Account)
                      .where(Account.code.in_(("1100", "1105", "1150")))).scalars().all()
    cash_ids = [a.id for a in cash]
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}

    def net_cash(d1, d2) -> float:
        rows = db.execute(
            select(JournalLine.debit, JournalLine.credit)
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .where(JournalLine.account_id.in_(cash_ids),
                   JournalEntry.date >= d1, JournalEntry.date < d2)).all()
        return round(sum(dr - cr for dr, cr in rows), 2)

    opening = net_cash(datetime(2000, 1, 1), start)
    closing = net_cash(datetime(2000, 1, 1), end)

    lines = db.execute(
        select(JournalLine, JournalEntry)
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .where(JournalLine.account_id.in_(cash_ids),
               JournalEntry.date >= start, JournalEntry.date < end)
        .order_by(JournalEntry.date, JournalEntry.id)).all()
    by_day: dict[str, dict] = {}
    for line, entry in lines:
        key = entry.date.strftime("%Y-%m-%d")
        day = by_day.setdefault(key, {"in": 0.0, "out": 0.0, "rows": []})
        amt = line.debit - line.credit
        if amt >= 0:
            day["in"] += amt
        else:
            day["out"] += -amt
        day["rows"].append({"entry": entry, "line": line, "amount": amt})
    days = [{"day": k, **v} for k, v in sorted(by_day.items())]
    return render(request, "cash_book.html", {
        "user": user, "start": start, "end": last, "days": days,
        "accs": accs, "opening": opening, "closing": closing,
        "total_in": round(sum(d["in"] for d in days), 2),
        "total_out": round(sum(d["out"] for d in days), 2),
        "page_title": "Cash Book"})


# ------------------------------------------------------------- ageing
BUCKETS = ("not_due", "0-30", "31-60", "61-90", "90+")


def _ageing_rows(db: Session, kind: str):
    """Open (unpaid) AR/AP items bucketed by days past due date."""
    model = Receivable if kind == "ar" else Payable
    partner = Customer if kind == "ar" else Supplier
    today = datetime.utcnow()
    partners = {p.id: p for p in db.execute(select(partner)).scalars()}
    items = db.execute(select(model)
                       .where(model.status != "paid")).scalars().all()
    rows = []
    for it in items:
        due = it.due_date or it.created_at
        overdue_days = (today - due).days
        if overdue_days <= 0:
            bucket = "not_due"
        elif overdue_days <= 30:
            bucket = "0-30"
        elif overdue_days <= 60:
            bucket = "31-60"
        elif overdue_days <= 90:
            bucket = "61-90"
        else:
            bucket = "90+"
        rows.append({"item": it, "partner": partners.get(
            it.customer_id if kind == "ar" else it.supplier_id),
            "balance": round(it.amount - it.paid, 2), "bucket": bucket,
            "overdue": overdue_days})
    rows.sort(key=lambda r: -r["overdue"])
    totals = {b: round(sum(r["balance"] for r in rows if r["bucket"] == b), 2)
              for b in BUCKETS}
    return rows, totals


@router.get("/accounting/ageing")
def ageing(request: Request, user=Depends(auth.require_user),
           db: Session = Depends(get_main_session)):
    _require_acct(user)
    kind = request.query_params.get("kind", "ar")
    if kind not in ("ar", "ap"):
        kind = "ar"
    rows, totals = _ageing_rows(db, kind)
    return render(request, "ageing.html", {
        "user": user, "kind": kind, "rows": rows, "totals": totals,
        "buckets": BUCKETS, "grand": round(sum(totals.values()), 2),
        "page_title": f"{'Receivables' if kind == 'ar' else 'Payables'} Ageing"})


# ============================================================ report exports
def _executed_by(user) -> str:
    who = getattr(user, "full_name", "") or user.username
    return f"{who} ({user.username}) · {user.role}"


def _file_response(fmt: str, title: str, period: str, user,
                   sheets: dict, slug: str):
    company = __import__("optiflow.config", fromlist=["config"]).app_identity()["name"]
    maker = report_io.workbook_bytes if fmt == "xlsx" else report_io.csv_bytes
    buf = maker(title, period, _executed_by(user), company, sheets)
    fname = f"{slug}_{report_io.filestamp()}.{fmt}"
    media = report_io.XLSX_MIME if fmt == "xlsx" else report_io.CSV_MIME
    return StreamingResponse(io.BytesIO(buf.getvalue()), media_type=media,
                             headers={"Content-Disposition":
                                      f'attachment; filename="{fname}"'})


def _tb_rows(db: Session, shop: int, since, until):
    rows = accounting.trial_balance(db, shop_id=shop or None, since=since, until=until)
    headers = ["Code", "Account", "Type", "Debits", "Credits", "Balance"]
    table = [[r["code"], r["name"], r["type"], round(r["debit"], 2),
              round(r["credit"], 2), round(r["balance"], 2)] for r in rows]
    return rows, headers, table


@router.get("/accounting/export/trial-balance.{fmt}")
def export_tb(fmt: str, request: Request, shop: int = 0,
              user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    rows, headers, table = _tb_rows(db, shop, since, until)
    period = f"{from_s or 'beginning'} → {to_s or 'today'}" + (f" · shop {shop}" if shop else "")
    return _file_response(fmt, "Trial Balance", period, user,
                          {"Trial Balance": (headers, table)}, "trial_balance")


@router.get("/accounting/export/pnl.{fmt}")
def export_pnl(fmt: str, request: Request, shop: int = 0,
               user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    d = accounting.pnl(db, shop_id=shop or None, since=since, until=until)
    branches = accounting.branch_pnl(db, since=since, until=until) if not shop else []
    period = f"{from_s or 'beginning'} → {to_s or 'today'}" + (f" · shop {shop}" if shop else "")
    main = [["Line", "Amount"],
            ["Goods revenue", round(d["goods_revenue"], 2)],
            ["Service revenue", round(d["service_revenue"], 2)]]
    if d["other_income"]:
        main.append(["Other income", round(d["other_income"], 2)])
    main += [["Total revenue", round(d["income"], 2)],
             ["Cost of Goods Sold", round(-d["cogs"], 2)]]
    if d.get("lab_fees"):
        main.append(["Lab & Surfacing Fees", round(-d["lab_fees"], 2)])
    main.append(["Gross Profit", round(d["gross_profit"], 2)])
    for r in d["opex_rows"]:
        main.append([f"{r['code']} {r['name']}", round(-r["balance"], 2)])
    main += [["Total operating expenses", round(-d["expense"], 2)],
             ["Operating profit", round(d["operating_profit"], 2)],
             ["NET PROFIT" if d["net_profit"] >= 0 else "NET LOSS",
              round(d["net_profit"], 2)]]
    sheets = {"P&L": (["Line", "Amount"], main)}
    if branches:
        sheets["Branch P&L"] = (
            ["Shop", "Revenue", "COGS", "Gross profit", "Expenses", "Net profit"],
            [[(f"{b['shop'].code} — {b['shop'].name}" if hasattr(b.get("shop"), "code") else str(b.get("shop") or "")),
              round(b.get("income", 0), 2), round(b.get("cogs", 0), 2),
              round(b.get("gross_profit", 0), 2), round(b.get("expense", 0), 2),
              round(b.get("net_profit", 0), 2)] for b in branches])
    return _file_response(fmt, "Profit & Loss", period, user, sheets, "pnl")


@router.get("/accounting/export/balance-sheet.{fmt}")
def export_bs(fmt: str, request: Request, shop: int = 0,
              user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    since, until, from_s, to_s = _period(request)
    d = accounting.balance_sheet(db, shop_id=shop or None, since=since, until=until)
    period = f"As of {to_s or 'today'}" + (f" · shop {shop}" if shop else "")
    rows = [["Current assets", "", ""], ["Code", "Account", "Balance"]]
    for r in d["current_assets"]:
        rows.append([r["code"], r["name"], round(r["balance"], 2)])
    rows.append(["Total current assets", "", round(d["current_assets_total"], 2)])
    rows.append(["Fixed assets", "", ""])
    for r in d["fixed_assets"]:
        rows.append([r["code"], r["name"], round(r["balance"], 2)])
    rows.append(["Total fixed assets", "", round(d["fixed_assets_total"], 2)])
    rows.append(["Liabilities", "", ""])
    for r in d["liability_rows"]:
        rows.append([r["code"], r["name"], round(r["balance"], 2)])
    rows.append(["Equity", "", ""])
    for r in d["equity_rows"]:
        rows.append([r["code"], r["name"], round(r["balance"], 2)])
    rows += [["", "", ""],
             ["Total assets", "", round(d["assets"], 2)],
             ["Total liabilities", "", round(d["liabilities"], 2)],
             ["Total equity", "", round(d["equity"], 2)],
             ["Balance check", "", round(d["balance"], 2)]]
    return _file_response(fmt, "Balance Sheet", period, user,
                          {"Balance Sheet": (["", "", ""], rows)}, "balance_sheet")


@router.get("/accounting/export/day-book.{fmt}")
def export_day_book(fmt: str, request: Request,
                    user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    _require_acct(user)
    day = _parse_date(request.query_params.get("date"), datetime.utcnow())
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    entries = db.execute(
        select(JournalEntry)
        .where(JournalEntry.date >= start, JournalEntry.date < end)
        .order_by(JournalEntry.date, JournalEntry.id)).scalars().all()
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}
    rows = []
    for e in entries:
        lines = db.execute(select(JournalLine).where(JournalLine.entry_id == e.id)
                           .order_by(JournalLine.id)).scalars().all()
        for l in lines:
            if not (l.debit or l.credit):
                continue
            a = accs[l.account_id]
            rows.append([e.date.strftime("%H:%M"), e.number, e.memo,
                         f"{a.code} {a.name}", round(l.debit, 2), round(l.credit, 2)])
    return _file_response(fmt, "Day Book", start.strftime("%d/%m/%Y"), user,
                          {"Day Book": (["Time", "JE #", "Memo", "Account", "Debit", "Credit"], rows)},
                          "day_book")


@router.get("/accounting/export/cash-book.{fmt}")
def export_cash_book(fmt: str, request: Request,
                     user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    _require_acct(user)
    start, last = _cash_book_period(request)
    end = last + timedelta(days=1)
    cash = db.execute(select(Account).where(Account.code.in_(("1100", "1105", "1150")))).scalars().all()
    cash_ids = [a.id for a in cash]
    lines = db.execute(
        select(JournalLine, JournalEntry)
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .where(JournalLine.account_id.in_(cash_ids),
               JournalEntry.date >= start, JournalEntry.date < end)
        .order_by(JournalEntry.date, JournalEntry.id)).all()
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}
    rows = []
    for line, entry in lines:
        a = accs[line.account_id]
        amt = round(line.debit - line.credit, 2)
        rows.append([entry.date.strftime("%d/%m/%Y %H:%M"), entry.number,
                     f"{a.code} {a.name}", entry.memo, amt,
                     "in" if amt >= 0 else "out"])
    period = f"{start.strftime('%d/%m/%Y')} → {last.strftime('%d/%m/%Y')}"
    return _file_response(fmt, "Cash Book", period, user,
                          {"Cash Book": (["Date", "JE #", "Cash account", "Memo", "Amount", "Direction"], rows)},
                          "cash_book")


@router.get("/accounting/export/ageing.{fmt}")
def export_ageing(fmt: str, request: Request, kind: str = "ar",
                  user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    _require_acct(user)
    if kind not in ("ar", "ap"):
        kind = "ar"
    rows, totals = _ageing_rows(db, kind)
    table = [["Partner", "Document", "Due date", "Balance", "Bucket", "Days overdue"]]
    for r in rows:
        p = r["partner"]
        table.append([getattr(p, "name", f"#{p.id}") if p else "—",
                      getattr(r["item"], "number", str(r["item"].id)),
                      getattr(r["item"], "due_date", "").__str__(),
                      r["balance"], r["bucket"], r["overdue"]])
    title = f"{'Receivables' if kind == 'ar' else 'Payables'} Ageing"
    return _file_response(fmt, title, "As of today", user,
                          {title: (["Partner", "Document", "Due date", "Balance", "Bucket", "Days overdue"], table[1:])},
                          f"{kind}_ageing")


@router.get("/accounting/export/gl.{fmt}")
def export_gl(fmt: str, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    entries = db.execute(select(JournalEntry).order_by(JournalEntry.id.desc()).limit(100)).scalars().all()
    accs = {a.id: a for a in db.execute(select(Account)).scalars()}
    rows = []
    for e in sorted(entries, key=lambda x: x.date):
        lines = db.execute(select(JournalLine).where(JournalLine.entry_id == e.id)
                           .order_by(JournalLine.id)).scalars().all()
        for l in lines:
            if not (l.debit or l.credit):
                continue
            a = accs[l.account_id]
            rows.append([e.date.strftime("%d/%m/%Y %H:%M"), e.number, e.memo,
                         f"{a.code} {a.name}", round(l.debit, 2), round(l.credit, 2)])
    return _file_response(fmt, "General Ledger (last 100 entries)", "As of today", user,
                          {"General Ledger": (["Date", "JE #", "Memo", "Account", "Debit", "Credit"], rows)},
                          "general_ledger")


# ============================================================ journal import
@router.get("/accounting/journal/import")
def journal_import_page(request: Request, user=Depends(auth.require_user)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    return render(request, "journal_import.html", {
        "user": user, "page_title": "Import Journal Entries"})


def _parse_import_date(raw: str) -> datetime | None:
    raw = (raw or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


@router.post("/accounting/journal/import")
async def journal_import(request: Request, file: UploadFile | None = None,
                         user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    form = await request.form()
    text = report_io.upload_text(file, str(form.get("csv", "") or ""))
    _, rows = report_io.parse_table(text)
    if not rows:
        return render(request, "journal_import.html", {
            "user": user, "error": "No data rows found — check the header row.",
            "page_title": "Import Journal Entries"})

    # group lines into entries by (date, memo); a missing memo groups as one
    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    for i, r in enumerate(rows):
        get = lambda k, d="": (r.get(k) or r.get(k.replace("_", "")) or d)  # noqa: E731
        when = _parse_import_date(get("date"))
        memo = get("memo") or get("narration") or "Imported journal"
        code = str(get("account") or get("account_code") or get("code") or "").strip()
        try:
            debit = float(get("debit", 0) or 0)
            credit = float(get("credit", 0) or 0)
        except ValueError:
            debit = credit = 0.0
        cc = get("cost_center_id") or None
        ce = get("cost_element_id") or None
        shop = get("shop_id") or None
        if not code or (not debit and not credit):
            continue
        key = (when.strftime("%Y-%m-%d") if when else f"row{i}", memo.strip())
        g = groups.setdefault(key, {"date": when, "memo": memo.strip(), "lines": [],
                                    "shop": shop})
        g["lines"].append((code, debit, credit,
                           int(cc) if cc else None, int(ce) if ce else None))
        order.append(key)

    imported = skipped = 0
    errors: list[str] = []
    seen: set[tuple] = set()
    acc_codes = {a.code for a in db.execute(select(Account)).scalars()}
    for key in dict.fromkeys(order):        # preserve first-seen order
        if key in seen:
            continue
        seen.add(key)
        g = groups[key]
        lines = [(c, d, cr, cc, ce) for c, d, cr, cc, ce in g["lines"]
                 if c in acc_codes]
        unknown = {c for c, *_ in g["lines"]} - acc_codes
        if unknown:
            skipped += 1
            errors.append(f"{key[1]}: unknown account(s) {', '.join(sorted(unknown))}")
            continue
        if len(lines) < 2:
            skipped += 1
            errors.append(f"{key[1]}: needs at least two lines")
            continue
        if abs(sum(l[1] for l in lines) - sum(l[2] for l in lines)) > 0.01:
            skipped += 1
            errors.append(f"{key[1]}: debits ≠ credits — not balanced")
            continue
        try:
            shop_id = int(g["shop"]) if g["shop"] else None
            cc_entry = next((l[3] for l in lines if l[3] is not None), None)
            ce_entry = next((l[4] for l in lines if l[4] is not None), None)
            accounting.post(db, g["memo"], lines, source="import",
                            user_id=user.id, shop_id=shop_id,
                            date=g["date"], cost_center_id=cc_entry,
                            cost_element_id=ce_entry)
            imported += 1
        except ValueError as exc:
            skipped += 1
            errors.append(f"{key[1]}: {exc}")
    db.commit()
    return redirect(f"/accounting?imported={imported}&skipped={skipped}"
                    + (f"&errors=1" if errors else ""))


# ============================================================ COA import
@router.get("/coa/import")
def coa_import_page(request: Request, user=Depends(auth.require_user)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    return render(request, "coa_import.html", {
        "user": user, "page_title": "Import Chart of Accounts"})


@router.post("/coa/import")
async def coa_import(request: Request, file: UploadFile | None = None,
                     user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting") or user.role == "admin"):
        raise HTTPException(403)
    from ..services.sync_capture import capture
    form = await request.form()
    text = report_io.upload_text(file, str(form.get("csv", "") or ""))
    _, rows = report_io.parse_table(text)
    valid_types = {"asset", "liability", "equity", "income", "expense"}
    existing = {a.code for a in db.execute(select(Account)).scalars()}
    imported = skipped = 0
    errors: list[str] = []
    for i, r in enumerate(rows):
        code = str(r.get("code") or r.get("account_code") or "").strip()
        name = str(r.get("name") or r.get("account_name") or "").strip()
        type_ = str(r.get("type") or "expense").strip().lower()
        if not code or not name:
            skipped += 1
            errors.append(f"row {i + 2}: code and name are required")
            continue
        if type_ not in valid_types:
            skipped += 1
            errors.append(f"row {i + 2}: unknown type '{type_}'")
            continue
        if code in existing:
            skipped += 1
            errors.append(f"row {i + 2}: account {code} already exists")
            continue
        acc = Account(code=code, name=name, type=type_)
        db.add(acc)
        db.flush()
        capture(db, acc)
        existing.add(code)
        imported += 1
    db.commit()
    return redirect(f"/coa?imported={imported}&skipped={skipped}"
                    + ("&errors=1" if errors else ""))
