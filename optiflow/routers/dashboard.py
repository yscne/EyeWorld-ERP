"""Dashboard: KPIs, charts and today-at-a-glance."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..services import customers as cust_svc, pricing
from ..models import (Sale, SaleLine, Product, Category, Payable, Receivable,
                      Shop, ChangeLog, Customer, Supplier, SalesOrder,
                      SalesOrderLine, PurchaseOrder, JournalEntry,
                      JournalLine, Account)
from ..web import can_open, current_shop_id, render, selling_shops
from ..services.common import stock_map
from ..services.accounting import pnl
from ..templates_ctx import SIDEBAR_SECTIONS

router = APIRouter()


@router.get("/help")
def help_page(request: Request, user=Depends(auth.require_user)):
    return render(request, "help.html", {"user": user, "page_title": "User Guide"})


@router.get("/help/training")
def training_guide(request: Request, user=Depends(auth.require_user)):
    return render(request, "training_guide.html", {"user": user,
                                                   "page_title": "Training Guide"})


@router.get("/help/training.docx")
def training_docx(user=Depends(auth.require_user)):
    """Download the full training course as a Word document."""
    from fastapi.responses import Response
    from ..services import training_doc
    data = training_doc.build()
    return Response(
        data,
        media_type=("application/vnd.openxmlformats-officedocument."
                    "wordprocessingml.document"),
        headers={"Content-Disposition":
                 'attachment; filename="OptiFlow_Training_Guide.docx"'})


def _today_range() -> tuple[datetime, datetime]:
    start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


@router.get("/dashboard")
def dashboard(request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session), days: int = 7):
    # Only administrators need the consolidated reports and chart payload.
    if user.role != "admin":
        return _staff_dashboard(request, db, user)

    start, end = _today_range()
    today_sales = db.execute(
        select(func.count(Sale.id), func.coalesce(func.sum(Sale.total), 0))
        .where(Sale.created_at >= start, Sale.created_at < end, Sale.ref_sale_id == None)  # noqa: E711
    ).one()
    refunds_today = db.execute(
        select(func.coalesce(func.sum(Sale.total), 0))
        .where(Sale.created_at >= start, Sale.created_at < end, Sale.ref_sale_id != None)  # noqa: E711
    ).scalar() or 0

    month_start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_net = db.execute(
        select(func.coalesce(func.sum(Sale.total - Sale.tax), 0))
        .where(Sale.created_at >= month_start, Sale.ref_sale_id == None)  # noqa: E711
    ).scalar() or 0
    month_cogs = db.execute(
        select(func.coalesce(func.sum(Sale.cost_total), 0))
        .where(Sale.created_at >= month_start, Sale.ref_sale_id == None)  # noqa: E711
    ).scalar() or 0

    low_stock = _low_stock(db)
    ar_open = db.execute(select(func.coalesce(func.sum(Receivable.amount - Receivable.paid), 0))
                         .where(Receivable.status != "paid")).scalar() or 0
    ap_open = db.execute(select(func.coalesce(func.sum(Payable.amount - Payable.paid), 0))
                         .where(Payable.status != "paid")).scalar() or 0

    recent = db.execute(select(Sale).order_by(Sale.id.desc()).limit(8)).scalars().all()
    shops = db.execute(select(Shop).where(Shop.active == True)).scalars().all()  # noqa: E712
    fin = pnl(db)

    charts = _chart_data(db, shops)

    # KPI snapshot (merged from the old /kpi page) — period selector 7/30/90.
    from .phase7_rt import _kpi_snapshot_safe
    days = days if days in (7, 30, 90) else 7
    kpi_snap = _kpi_snapshot_safe(db, days)
    kpi_max_rev = max((v for _, v in kpi_snap["trend"]), default=1.0) or 1.0

    # notices from head office: a shop's own, or every shop's for an admin
    from ..services import discounts, notices as notices_svc
    shop_notices = notices_svc.unread(db, [user.shop_id] if user.shop_id else None, 20)

    return render(request, "dashboard.html", {
        "user": user, "shop_notices": shop_notices, "disc_waiting": discounts.waiting(db, user),
        "notice_shops": {s.id: s for s in shops},
        "kpi_today_count": today_sales[0], "kpi_today_total": today_sales[1],
        "kpi_refunds": refunds_today, "kpi_month_revenue": month_net,
        "kpi_month_margin": round(month_net - month_cogs, 2),
        "margin_pct": round(100 * (month_net - month_cogs) / month_net, 1) if month_net else 0,
        "low_stock": low_stock, "ar_open": ar_open, "ap_open": ap_open,
        "recent_sales": recent, "shops": shops, "fin": fin,
        "charts": charts, "charts_json": json.dumps(charts),
        "kpi_snap": kpi_snap, "kpi_max_rev": kpi_max_rev, "days": days,
        "page_title": "Dashboard",
    })


# ------------------------------------------------------------------ charts
def _chart_data(db: Session, shops) -> dict:
    """Live datasets for the dashboard charts (last 30 days unless noted)."""
    now = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    d30, d14 = now - timedelta(days=30), now - timedelta(days=14)

    # -- 14-day revenue & order trend
    rows = db.execute(
        select(func.date(Sale.created_at), func.coalesce(func.sum(Sale.total - Sale.tax), 0),
               func.count(Sale.id))
        .where(Sale.created_at >= d14, Sale.ref_sale_id == None)  # noqa: E711
        .group_by(func.date(Sale.created_at)).order_by(func.date(Sale.created_at))
    ).all()
    trend = {"dates": [str(r[0]) for r in rows],
             "revenue": [round(float(r[1]), 2) for r in rows],
             "orders": [int(r[2]) for r in rows]}

    # -- category mix by revenue (30d)
    line_rev = func.coalesce(func.sum(pricing.net_sql(SaleLine)), 0)
    cat_rows = db.execute(
        select(Category.name, line_rev)
        .join(Product, Product.category_id == Category.id)
        .join(SaleLine, SaleLine.product_id == Product.id)
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(Sale.created_at >= d30, Sale.ref_sale_id == None)  # noqa: E711
        .group_by(Category.name).order_by(line_rev.desc())
    ).all()
    cat_mix = {"labels": [r[0] for r in cat_rows],
               "values": [round(float(r[1]), 2) for r in cat_rows]}

    # -- revenue by shop (30d) with margin
    shop_rows = db.execute(
        select(Shop.code, func.coalesce(func.sum(Sale.total - Sale.tax), 0),
               func.coalesce(func.sum(Sale.cost_total), 0))
        .join(Sale, Sale.shop_id == Shop.id)
        .where(Sale.created_at >= d30, Sale.ref_sale_id == None)  # noqa: E711
        .group_by(Shop.code).order_by(func.sum(Sale.total - Sale.tax).desc())
    ).all()
    per_shop = {"labels": [r[0] for r in shop_rows],
                "revenue": [round(float(r[1]), 2) for r in shop_rows],
                "margin": [round(float(r[1]) - float(r[2]), 2) for r in shop_rows]}

    # -- top products by revenue (30d)
    prod_rows = db.execute(
        select(Product.name, line_rev, func.coalesce(func.sum(SaleLine.qty), 0))
        .join(SaleLine, SaleLine.product_id == Product.id)
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(Sale.created_at >= d30, Sale.ref_sale_id == None)  # noqa: E711
        .group_by(Product.name).order_by(line_rev.desc())
        .limit(8)
    ).all()
    top_products = {"labels": [r[0] for r in prod_rows],
                    "revenue": [round(float(r[1]), 2) for r in prod_rows],
                    "qty": [float(r[2]) for r in prod_rows]}

    # -- payment mix (30d) — from the payments ledger, not the denormalized
    #    sale flag (which POS flows don't always populate)
    from ..models import Payment
    pay_rows = db.execute(
        select(Payment.method, func.coalesce(func.sum(Payment.amount), 0))
        .join(Sale, Sale.id == Payment.sale_id)
        .where(Sale.created_at >= d30)
        .group_by(Payment.method)
    ).all()
    pay_mix = {"labels": [r[0] for r in pay_rows],
               "values": [round(float(r[1]), 2) for r in pay_rows]}

    return {"trend": trend, "cat_mix": cat_mix, "per_shop": per_shop,
            "top_products": top_products, "pay_mix": pay_mix}


def _low_stock(db: Session, limit: int = 10):
    from ..models import StockMove
    qty = stock_map(db)
    products = db.execute(select(Product).where(Product.active == True,
                                                Product.kind != "service")).scalars().all()  # noqa: E712
    rows = []
    for p in products:
        total = qty.get(p.id, 0.0)
        if total <= p.min_level:
            rows.append({"product": p, "qty": total})
    rows.sort(key=lambda r: r["qty"])
    return rows[:limit]


# ------------------------------------------------------------------ search
@router.get("/search")
def search(request: Request, user=Depends(auth.require_user),
           db: Session = Depends(get_main_session)):
    q = (request.query_params.get("q") or "").strip()
    results = {"customers": [], "products": [], "sales": [],
               "orders": [], "suppliers": []}
    if q:
        from ..services.barcodes import resolve
        hit = resolve(db, q)
        if hit is not None and hit.lens is not None and hit.lens.order_id:
            # a custom lens's barcode: open its order
            from ..web import redirect
            return redirect(f"/orders/{hit.lens.order_id}#lens-{hit.lens.code}")
        like = f"%{q}%"
        results["customers"] = db.execute(
            select(Customer).where(cust_svc.matches(q) | Customer.phone.like(like) | Customer.email.like(like))
            .order_by(func.lower(Customer.name), Customer.id).limit(cust_svc.SEARCH_MOST)).scalars().all()
        results["products"] = db.execute(
            select(Product).where(Product.name.like(like) |
                                  Product.sku.like(like) |
                                  Product.barcode.like(like) |
                                  Product.item_no.like(like))
            .limit(8)).scalars().all()
        if hit is not None and hit.product is not None:
            # a scanned shop barcode names this one product
            results["products"] = [hit.product] + [p for p in results["products"] if p.id != hit.product.id][:7]
        results["sales"] = db.execute(
            select(Sale).where(Sale.number.like(like))
            .order_by(Sale.id.desc()).limit(8)).scalars().all()
        results["orders"] = db.execute(
            select(SalesOrder).where(SalesOrder.number.like(like))
            .order_by(SalesOrder.id.desc()).limit(8)).scalars().all()
        results["suppliers"] = db.execute(
            select(Supplier).where(Supplier.name.like(like) |
                                   Supplier.code.like(like))
            .limit(8)).scalars().all()
    hits = sum(len(v) for v in results.values())
    return render(request, "search.html", {
        "user": user, "q": q, "results": results, "hits": hits,
        "page_title": "Search"})


# ---------------------------------------------------------------- section hubs
def _slug(title: str) -> str:
    return (title.lower().replace("&", " ").replace(",", " ")
            .replace("-", " ").split()[0] if title else "")


def _hub_group(user, key: str):
    """(title, subs) for the sidebar group whose slug matches `key`."""
    for group in SIDEBAR_SECTIONS.get(user.role, SIDEBAR_SECTIONS["cashier"]):
        if _slug(group["title"]) == key:
            return group
    return None


@router.get("/hub/{key}")
def hub(key: str, request: Request, user=Depends(auth.require_user),
        db: Session = Depends(get_main_session)):
    from ..services import hubs as hub_svc
    group = _hub_group(user, key)
    if not group:
        raise HTTPException(404, "section not found")

    def opens(path) -> bool:
        return not str(path or "").startswith("/") or can_open(user, str(path).split("?")[0])
    # only show a role the screens it may open
    group = {**group, "subs": [{**s, "items": items} for s in group["subs"]
                               if (items := [i for i in s["items"] if opens(i["path"])])]}
    flow = [f for f in hub_svc.FLOWS.get(key, []) if opens(f["path"])]
    data = hub_svc.intel(db, key)
    data = {"kpis": [k for k in data.get("kpis", []) if opens(k.get("href"))],
            "panels": [{**p, "rows": [r for r in p["rows"] if len(r) < 3 or opens(r[2])]}
                       for p in data.get("panels", []) if opens(p["path"])]}
    return render(request, "hub.html", {
        "user": user, "group": group, "key": key, "flow": flow,
        "kpis": data.get("kpis", []), "panels": data.get("panels", []),
        "page_title": group["title"]})


_ACTIONS = {
    "cashier": [("/pos", "Point of sale"), ("/orders/new", "New sales order"), ("/visits", "Patient visits")],
    "manager": [("/orders", "Sales orders"), ("/approvals", "Approvals"), ("/inventory", "Stock levels")],
    "optometrist": [("/exams/new", "New eye test"), ("/customers/new", "New patient"), ("/appointments/day", "Diary")],
    "technician": [("/exams/new", "New eye test"), ("/inventory", "Stock levels"), ("/inventory/labels", "Print labels")],
    "doctor": [("/exams?status=waiting", "Review tests"), ("/customers", "All patients")],
    "head_office": [("/head-office", "Head Office"), ("/purchasing/new", "New purchase order"),
                    ("/transfers/new", "Move stock")],
    "accountant": [("/accounting", "General ledger"), ("/vouchers", "Vouchers"), ("/recon", "Bank reconciliation")],
    "hr_officer": [("/hr", "HR management"), ("/staff", "Staff"), ("/payroll", "Payroll")],
}


def _staff_dashboard(request, db, user):
    from urllib.parse import urlsplit
    from ..models import (AttendanceDay, EyeExam, GRN, LeaveRequest, Prescription, PurchaseInvoice,
                          Shift, Staff, StockCheck, StockRequest, Transfer, Visit)
    from ..services import discounts, notices

    role = user.role
    sid = None if role == "head_office" else user.shop_id
    if role in ("cashier", "manager") and not sid:
        sid = current_shop_id(request, selling_shops(db, user))
    start, end = _today_range()
    cards = []

    def visible(path):
        return can_open(user, urlsplit(path).path)

    def add(path, label, value, sub):
        if visible(path):
            cards.append(dict(path=path, label=label, value=value, sub=sub))

    def scoped(stmt, model):
        return stmt.where(model.shop_id == sid) if sid else stmt

    def count(model, *where):
        return db.scalar(scoped(select(func.count(model.id)).where(*where), model))

    if role in ("cashier", "manager"):
        shift = count(Shift, Shift.status == "open")
        add("/pos", "Till shift", "Open" if shift else "Closed",
            "Manage drawer in POS" if shift else "Open in POS before taking cash")
        sales = select(func.count(Sale.id), func.sum(Sale.total)).where(
            Sale.created_at >= start, Sale.created_at < end, Sale.ref_sale_id.is_(None))
        if role == "cashier":
            sales = sales.where(Sale.cashier_id == user.id)
        n, total = db.execute(scoped(sales, Sale)).one()
        add("/sales", "My sales today" if role == "cashier" else "Branch sales today",
            f"₹{total or 0:,.2f}", f"{n} invoices before refunds")
        active = SalesOrder.status.in_(("open", "partial"))
        add("/orders", "Open sales orders", count(SalesOrder, active), "Includes partial deliveries")
        add("/orders", "Ready for pickup", count(SalesOrder, active, SalesOrder.workflow_stage == "ready_for_pickup"),
            "Awaiting collection")
        if role == "manager":
            add("/stock-requests", "Stock requests", count(StockRequest, StockRequest.status.in_(("pending", "ordering"))),
                "Awaiting Head Office")
    elif role in ("doctor", "optometrist", "technician"):
        if role != "doctor":
            add("/visits", "Waiting for eye test", count(Visit, Visit.stage == "test"), "Open visits")
        add("/exams", "Eye tests today", count(EyeExam, EyeExam.exam_date >= start, EyeExam.exam_date < end),
            "Test records")
        waiting = select(func.count(EyeExam.id)).outerjoin(Prescription, Prescription.exam_id == EyeExam.id).where(
            EyeExam.exam_date >= datetime.utcnow() - timedelta(days=7), Prescription.prescribed_at.is_(None))
        add("/exams?status=waiting", "Awaiting prescription", db.scalar(scoped(waiting, EyeExam)), "Last 7 days")
        if role == "doctor":
            add("/exams?status=done", "Prescriptions today", count(Prescription, Prescription.prescribed_at >= start,
                Prescription.prescribed_at < end), "Signed prescriptions")
    elif role == "head_office":
        add("/head-office#requests", "Requests waiting", count(StockRequest, StockRequest.status.in_(("pending", "ordering"))),
            "From the shops")
        add("/head-office#incoming", "Purchase orders open",
            count(PurchaseOrder, PurchaseOrder.status.in_(("submitted", "partial"))), "Awaiting goods")
        add("/head-office#receiving", "Goods to check", count(StockRequest, StockRequest.status == "at_ho")
            + count(StockCheck, StockCheck.status == "waiting"), "Incoming quality checks")
        add("/head-office#outgoing", "Transfers on the way", count(Transfer, Transfer.status == "in_transit"),
            "Awaiting receipt")
    elif role == "hr_officer":
        staff = scoped(select(Staff.id).where(Staff.active.is_(True)), Staff)
        add("/staff", "Active staff", count(Staff, Staff.active.is_(True)), "Employee records")
        present = db.scalar(select(func.count(func.distinct(AttendanceDay.staff_id))).where(
            AttendanceDay.staff_id.in_(staff), AttendanceDay.day >= start, AttendanceDay.day < end,
            AttendanceDay.status.in_(("present", "late"))))
        add("/hr", "Present today", present, "Includes late arrivals")
        pending = db.scalar(select(func.count(LeaveRequest.id)).where(
            LeaveRequest.staff_id.in_(staff), LeaveRequest.status == "pending"))
        add("/hr", "Leave requests", pending, "Awaiting review")
    elif role == "accountant":
        cash = (select(func.sum(JournalLine.debit - JournalLine.credit))
                .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
                .join(Account, JournalLine.account_id == Account.id)
                .where(Account.code.in_(("1100", "1105", "1150", "1120"))))
        ar = select(func.sum(Receivable.amount - Receivable.paid)).where(Receivable.status != "paid")
        ap = select(func.sum(Payable.amount - Payable.paid)).where(Payable.status != "paid")
        if sid:
            ar = ar.where(Receivable.sale_id.in_(select(Sale.id).where(Sale.shop_id == sid)))
            ap = ap.where((Payable.grn_id.in_(select(GRN.id).where(GRN.shop_id == sid))) |
                          (Payable.invoice_id.in_(select(PurchaseInvoice.id).where(PurchaseInvoice.shop_id == sid))))
        add("/accounting", "Cash and bank", f"₹{db.scalar(scoped(cash, JournalEntry)) or 0:,.2f}", "Ledger balance")
        add("/accounting/receivables", "Receivables", f"₹{db.scalar(ar) or 0:,.2f}", "Customers owe")
        add("/accounting/payables", "Payables", f"₹{db.scalar(ap) or 0:,.2f}", "Due to suppliers")

    shop = db.get(Shop, sid) if sid else None
    return render(request, "dashboard.html", {
        "user": user, "page_title": "Dashboard", "scope_name": shop.name if shop else "All shops",
        "actions": [(path, label) for path, label in _ACTIONS.get(role, []) if visible(path)],
        "role_cards": cards, "disc_waiting": discounts.waiting(db, user) if visible("/approvals") else [],
        "shop_notices": notices.unread(db, [sid], 20) if role in ("manager", "cashier") and sid else [],
        "notice_shops": {sid: shop} if shop else {},
    })
