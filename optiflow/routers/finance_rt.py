"""Finance routers: expenses, petty cash, payroll, taxes, VAT return."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Expense, PayrollRun, PettyCashTxn, Shop, Staff, TaxRate)
from ..web import render, redirect, parse_date, posted_shop_id, shop_context
from ..services import finance
from ..services.sync_capture import txn

router = APIRouter()


EXPENSE_CATEGORIES = [
    ("rent", "Rent"), ("electricity", "Electricity"), ("water", "Water"),
    ("internet", "Internet & Phone"), ("welfare", "Staff Welfare & Pantry"),
    ("transport", "Staff Transport / Bus Fare"), ("marketing", "Marketing"),
    ("courier", "Courier & Stationery"), ("repairs", "Repairs & Maintenance"),
    ("professional", "Professional / Doctor Fees"), ("lab", "Lab & Surfacing Fees"),
    ("insurance", "Insurance"), ("bank", "Bank Charges"), ("misc", "Miscellaneous"),
]
PETTY_CATEGORIES = [
    ("tea", "Tea / Coffee / Water"), ("food", "Staff Food"),
    ("bus", "Bus Fare / Transport"), ("courier", "Courier"),
    ("stationery", "Stationery"), ("misc", "Miscellaneous"),
]


def _f(form, key: str, default: float = 0.0) -> float:
    try:
        return float(form.get(key, default) or default)
    except (TypeError, ValueError):
        return default


def _shops(db):
    return db.execute(select(Shop).order_by(Shop.id)).scalars().all()


# ------------------------------------------------------------------ expenses
@router.get("/expenses")
def expenses_page(request: Request, shop: int = 0, cat: str = "",
                  user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    q = select(Expense).order_by(Expense.spent_on.desc()).limit(200)
    if shop:
        q = q.where(Expense.shop_id == shop)
    if cat:
        q = q.where(Expense.category == cat)
    rows = db.execute(q).scalars().all()
    total = sum(e.amount for e in rows)
    ctx = shop_context(request, db, user, "expenseForm")
    return render(request, "expenses.html", {
        "user": user, "rows": rows, "total": total,
        **ctx, "shop_sel": shop,
        "categories": EXPENSE_CATEGORIES, "cat_sel": cat,
        "petty_bal": {s.id: finance.petty_balance(db, s.id) for s in ctx["shops"]},
        "petty_cats": PETTY_CATEGORIES,
        "centers": db.execute(select(Shop).order_by(Shop.id)).scalars().all(),
        "vat_help": 0.15,
    })


@router.post("/expenses/new")
async def expense_new(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    form = await request.form()
    cat = str(form.get("category", "misc"))
    try:
        amount = float(form.get("amount", "0"))
    except ValueError:
        amount = 0.0
    try:
        vat = float(form.get("vat_rate", "0") or 0)
    except ValueError:
        vat = 0.0
    cc = form.get("cost_center_id") or None
    spent_on = form.get("spent_on") or None
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    with txn():
        finance.create_expense(
            db, shop_id=shop_id,
            category=cat, amount=amount,
            pay_method=form.get("pay_method", "cash"),
            vendor=form.get("vendor", ""), description=form.get("description", ""),
            spent_on=parse_date(spent_on) if spent_on else None,
            user_id=user.id if user else 0,
            cost_center_id=int(cc) if cc else None,
            vat_rate=vat,
        )
    return redirect("/expenses")


@router.post("/petty/spend")
async def petty_spend_route(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    form = await request.form()
    try:
        amount = float(form.get("amount", "0"))
    except ValueError:
        amount = 0.0
    spent_on = form.get("spent_on") or None
    finance.petty_spend(
        db, shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
        category=form.get("category", "misc"), amount=amount,
        note=form.get("note", ""), handled_by=form.get("handled_by", ""),
        spent_on=parse_date(spent_on) if spent_on else None,
        user_id=user.id if user else 0,
    )
    return redirect("/expenses")


@router.post("/petty/topup")
async def petty_topup_route(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    form = await request.form()
    try:
        amount = float(form.get("amount", "0"))
    except ValueError:
        amount = 0.0
    finance.petty_topup(
        db, shop_id=posted_shop_id(request, db, user, form.get("shop_id")), amount=amount,
        note=form.get("note", ""), handled_by=form.get("handled_by", ""),
        user_id=user.id if user else 0,
    )
    return redirect("/expenses")


@router.get("/petty")
def petty_page(request: Request, shop: int = 0,
               user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    q = select(PettyCashTxn).order_by(PettyCashTxn.created_at.desc()).limit(200)
    if shop:
        q = q.where(PettyCashTxn.shop_id == shop)
    rows = db.execute(q).scalars().all()
    return render(request, "petty.html", {
        "user": user, "rows": rows, "shops": _shops(db), "shop_sel": shop,
        "all_shops": {s.id: s for s in _shops(db)},
        "balance": finance.petty_balance(db, shop or None),
        "categories": PETTY_CATEGORIES,
    })


# ------------------------------------------------------------------ payroll
def _require_hr(user=Depends(auth.require_user)) -> object:
    """Payroll is HR-restricted: admin/manager/accountant/hr_officer only."""
    from fastapi import HTTPException
    if not auth.has_perm(user, "hr"):
        raise HTTPException(403, "Payroll is restricted to HR roles")
    return user


@router.get("/payroll")
def payroll_page(request: Request, user=Depends(_require_hr),
                 db: Session = Depends(get_main_session)):
    runs = db.execute(
        select(PayrollRun).order_by(PayrollRun.id.desc()).limit(24)).scalars().all()
    staff = db.execute(
        select(Staff).where(Staff.active == True).order_by(Staff.emp_no)).scalars().all()  # noqa: E712
    return render(request, "payroll.html", {
        "user": user, "runs": runs, "staff": staff, "shops": _shops(db),
        "month": datetime.utcnow().strftime("%Y-%m"),
    })


@router.post("/payroll/run")
async def payroll_run(request: Request, user=Depends(_require_hr),
                      db: Session = Depends(get_main_session)):
    form = await request.form()
    month = str(form.get("month") or datetime.utcnow().strftime("%Y-%m"))
    shop_raw = form.get("shop_id") or ""
    with txn():
        finance.run_payroll(
            db, month=month,
            shop_id=int(shop_raw) if shop_raw else None,
            user_id=user.id if user else 0,
        )
    return redirect("/payroll")


@router.get("/payroll/{run_id}")
def payroll_view(request: Request, run_id: int,
                 user=Depends(_require_hr), db: Session = Depends(get_main_session)):
    run = db.get(PayrollRun, run_id)
    rows = finance.payslip_rows(db, run_id)
    return render(request, "payroll_view.html", {
        "user": user, "run": run, "rows": rows,
    })


# ------------------------------------------------------------------ taxes
@router.get("/taxes")
def taxes_page(request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    rates = db.execute(select(TaxRate).order_by(TaxRate.code)).scalars().all()
    now = datetime.utcnow()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    vr = finance.vat_return(db, month_start, month_start + timedelta(days=32))
    return render(request, "taxes.html", {
        "user": user, "rates": rates, "vat": vr,
    })


@router.post("/taxes/rates/new")
async def tax_rate_new(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    form = await request.form()
    try:
        pct = float(form.get("pct", "0") or 0) / 100.0
    except ValueError:
        pct = 0.0
    with txn():
        db.add(TaxRate(
            code=str(form.get("code", "")).strip(),
            name=str(form.get("name", "")).strip(),
            rate=pct, kind=str(form.get("kind", "both")),
            inclusive=form.get("inclusive") == "on",
        ))
    return redirect("/taxes")


@router.post("/taxes/rates/{rate_id}/edit")
async def tax_rate_edit(rate_id: int, request: Request,
                        user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    tr = db.get(TaxRate, rate_id)
    if not tr:
        raise HTTPException(404)
    form = await request.form()
    try:
        pct = float(form.get("pct", "0") or 0) / 100.0
    except ValueError:
        pct = tr.rate
    with txn():
        code = str(form.get("code", "") or "").strip()
        name = str(form.get("name", "") or "").strip()
        if code:
            tr.code = code
        if name:
            tr.name = name
        was, tr.rate = tr.rate, max(0.0, min(1.0, pct))
        if abs(was - tr.rate) > 1e-9:
            # products sold at this rate follow it
            from ..models import Product
            from ..services.sync_capture import capture
            for p in db.execute(select(Product).where(Product.tax_rate_id == tr.id)).scalars():
                if abs((p.tax_rate or 0) - was) < 1e-9:
                    p.tax_rate = tr.rate
                    capture(db, p, "update")
        kind = str(form.get("kind", tr.kind) or tr.kind)
        if kind in ("both", "output", "input"):
            tr.kind = kind
        tr.inclusive = form.get("inclusive") == "on"
        tr.active = form.get("active") == "on"
    return redirect("/taxes")


@router.get("/taxes/vat-return")
def vat_return_page(request: Request, months: int = 3,
                    user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    now = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    periods = []
    for i in range(months - 1, -1, -1):
        y, m = now.year, now.month - i
        while m <= 0:
            m += 12
            y -= 1
        start = datetime(y, m, 1)
        end = datetime(y + (m == 12), (m % 12) + 1, 1)
        periods.append(finance.vat_return(db, start, end))
    return render(request, "vat_return.html", {
        "user": user, "periods": periods,
    })
