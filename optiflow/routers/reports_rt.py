"""Reports: sales analytics, stock health, Excel/PDF export."""
from __future__ import annotations

import io
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_main_session
from ..models import Brand, Category, Product, Sale, SaleLine, Shop, StockMove, Customer
from ..services import reports as reports_svc
from ..web import render, redirect, parse_date

router = APIRouter()


@router.get("/reports")
def reports_home(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    days = int(request.query_params.get("days", 30))
    since = datetime.utcnow() - timedelta(days=days)
    sales = db.execute(select(Sale).where(Sale.created_at >= since)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    by_shop: dict[int, dict] = {}
    for s in sales:
        if s.ref_sale_id is not None:
            continue
        r = by_shop.setdefault(s.shop_id, {"count": 0, "revenue": 0.0, "cogs": 0.0, "tax": 0.0})
        r["count"] += 1
        r["revenue"] += s.subtotal
        r["cogs"] += s.cost_total
        r["tax"] += s.tax
    for r in by_shop.values():
        r["margin"] = round(r["revenue"] - r["cogs"], 2)
        r["margin_pct"] = round(100 * r["margin"] / r["revenue"], 1) if r["revenue"] else 0

    top = reports_svc.top_products(db, since, 10)
    slow = reports_svc.slow_movers(db, since, 10)
    # ---- payroll & overhead rollup (HR-restricted detail, summary here)
    can_hr = auth.has_perm(user, "hr")
    overhead: list[dict] = []
    if can_hr:
        from ..models import Commission, PayrollRun
        runs = db.execute(
            select(PayrollRun).where(PayrollRun.created_at >= since)
            .order_by(PayrollRun.month)).scalars().all()
        month_rev: dict[str, float] = {}
        for s in sales:
            if s.ref_sale_id is not None:
                continue
            key = s.created_at.strftime("%Y-%m")
            month_rev[key] = month_rev.get(key, 0.0) + s.subtotal
        comm_by_month: dict[str, float] = {}
        for c in db.execute(
                select(Commission).where(Commission.paid == True,  # noqa: E712
                                         Commission.created_at >= since)).scalars().all():
            comm_by_month[c.month] = comm_by_month.get(c.month, 0.0) + c.amount
        for run in runs:
            rev = month_rev.get(run.month, 0.0)
            overhead.append({
                "month": run.month, "number": run.number,
                "gross": run.gross_total, "deductions": run.deduction_total,
                "net": run.net_total,
                "commissions": round(comm_by_month.get(run.month, 0.0), 2),
                "revenue": round(rev, 2),
                "pct": round(100 * (run.gross_total + comm_by_month.get(run.month, 0.0)) / rev, 1)
                       if rev else 0,
            })
    return render(request, "reports.html", {
        "user": user, "days": days, "by_shop": by_shop, "shops": shops,
        "top": top, "slow": slow, "overhead": overhead, "can_hr": can_hr,
        "page_title": "Management Reports",
    })


@router.get("/reports/stock")
def stock_report_page(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Stock Report [Date Wise]: opening/purchase/sales/return/closing per product."""
    qp = request.query_params
    today = datetime.utcnow().date()
    d_to = qp.get("to") or today.isoformat()
    d_from = qp.get("from") or (today - timedelta(days=30)).isoformat()
    try:
        since = parse_date(d_from).replace(hour=0, minute=0, second=0)
        until = parse_date(d_to).replace(hour=23, minute=59, second=59)
    except ValueError:
        raise HTTPException(400, "bad dates")
    category_id = int(qp.get("category_id", 0) or 0) or None
    stock_filter = qp.get("filter", "all")
    if stock_filter not in ("all", "with", "zero", "minus"):
        stock_filter = "all"
    shop_raw = qp.get("shop_id", "")
    shop_id = int(shop_raw) if shop_raw else None
    brand_id = int(qp.get("brand_id", 0) or 0) or None
    barcode = qp.get("barcode", "")
    rows = reports_svc.datewise_stock(db, shop_id, since, until,
                                      category_id=category_id,
                                      stock_filter=stock_filter,
                                      brand_id=brand_id, barcode=barcode)
    totals = {k: round(sum(r[k] for r in rows), 2) for k in
              ("opening", "purchase", "purchase_rtn", "sales", "sales_return",
               "closing", "purchase_value", "sales_value")}
    cats = db.execute(select(Category).order_by(Category.name)).scalars().all()
    shops = db.execute(select(Shop).order_by(Shop.name)).scalars().all()
    brands = db.execute(select(Brand).where(Brand.active == True)  # noqa: E712
                        .order_by(Brand.name)).scalars().all()
    cur_shop = db.get(Shop, shop_id) if shop_id else None
    return render(request, "report_stock.html", {
        "user": user, "rows": rows, "totals": totals,
        "from": d_from, "to": d_to, "cats": cats, "shops": shops,
        "brands": brands,
        "f_cat": category_id or 0, "f_filter": stock_filter, "f_shop": shop_raw,
        "f_brand": brand_id or 0, "f_barcode": barcode,
        "cur_shop": cur_shop,
        "page_title": "Stock Report (Date Wise)"})


@router.get("/reports/stock/export.{fmt}")
def stock_report_export(fmt: str, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    from ..models import Shop
    qp = request.query_params
    today = datetime.utcnow().date()
    d_to = qp.get("to") or today.isoformat()
    d_from = qp.get("from") or (today - timedelta(days=30)).isoformat()
    since = parse_date(d_from).replace(hour=0, minute=0, second=0)
    until = parse_date(d_to).replace(hour=23, minute=59, second=59)
    category_id = int(qp.get("category_id", 0) or 0) or None
    stock_filter = qp.get("filter", "all")
    shop_raw = qp.get("shop_id", "")
    shop_id = int(shop_raw) if shop_raw else None
    brand_id = int(qp.get("brand_id", 0) or 0) or None
    barcode = qp.get("barcode", "")
    from .accounting_rt import _file_response
    rows = reports_svc.datewise_stock(db, shop_id, since, until,
                                      category_id=category_id,
                                      stock_filter=stock_filter,
                                      brand_id=brand_id, barcode=barcode)
    headers = ["Category", "Sub Category", "BarCode", "SKU", "Product", "Manufacturer",
               "Opening", "Purchase Rtn", "Purchase", "Sales", "Sales Return",
               "Adjust/Other", "Closing", "Purchase Rate", "Sales Rate",
               "Purchase Value", "Sales Value"]
    table = [[r["category"], r["sub_category"], r["barcode"], r["product"].sku,
              r["product"].name, r["brand"],
              r["opening"], r["purchase_rtn"], r["purchase"], r["sales"],
              r["sales_return"], r["other"], r["closing"], r["purchase_rate"],
              r["sales_rate"], r["purchase_value"], r["sales_value"]] for r in rows]
    trow = ["", "", "", "", "TOTAL", "",
            totals_row(rows, "opening"), totals_row(rows, "purchase_rtn"),
            totals_row(rows, "purchase"), totals_row(rows, "sales"),
            totals_row(rows, "sales_return"), totals_row(rows, "other"),
            totals_row(rows, "closing"), "", "",
            totals_row(rows, "purchase_value"), totals_row(rows, "sales_value")]
    period = f"{since.strftime('%d/%m/%Y')} to {until.strftime('%d/%m/%Y')}"
    if shop_id:
        shop = db.get(Shop, shop_id)
        period += f" · {shop.name}" if shop else ""
    return _file_response(fmt, "Stock Report (Date Wise)", period, user,
                          {"Stock DateWise": (headers, table + [trow])},
                          f"stock_report_datewise_{d_from}_{d_to}")


def totals_row(rows, key):
    return round(sum(r[key] for r in rows), 2)


@router.get("/reports/export/sales.xlsx")
def export_sales_xlsx(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    buf = reports_svc.sales_workbook(db)
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=sales_report.xlsx"},
    )


@router.get("/reports/export/inventory.xlsx")
def export_inventory_xlsx(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    buf = reports_svc.inventory_workbook(db)
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=inventory_report.xlsx"},
    )


@router.get("/reports/export/pnl.pdf")
def export_pnl_pdf(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services.accounting import pnl
    data = pnl(db)
    buf = reports_svc.pnl_pdf(data)
    return StreamingResponse(io.BytesIO(buf.getvalue()), media_type="application/pdf",
                             headers={"Content-Disposition": "attachment; filename=pnl.pdf"})


# ------------------------------------------------------- data reset (+ demo-node sample loader)
def _data_reset_page(request: Request, user, db: Session, **ctx):
    from ..services import demo_data
    return render(request, "training.html", {
        "user": user, "can_load": demo_data.has_sample_catalog(db),
        "page_title": "Data Reset", **ctx})


@router.get("/reports/training")
def training_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can open Data Reset")
    return _data_reset_page(request, user, db)


@router.post("/reports/training/load")
async def training_load(request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can load sample data")
    from ..services import demo_data
    form = await request.form()
    months = int(form.get("months", 3) or 3)
    reset = form.get("reset") == "on"
    shops = int(form.get("shops", 6) or 0)
    try:
        stats = demo_data.generate(months=months, reset=reset, shops=shops)
    except ValueError as e:
        return _data_reset_page(request, user, db, error=str(e))
    return redirect(f"/dashboard?demo=1&sales={stats['sales']}&days={stats['days']}")


@router.post("/reports/training/reset")
async def training_reset(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can reset data")
    from ..services import demo_data
    confirm = (await request.form()).get("confirm", "")
    if confirm.strip().upper() != "RESET":
        return _data_reset_page(request, user, db,
                                error="Type RESET (in capitals) to confirm the wipe.")
    wiped = demo_data.reset_ledger()
    total = sum(wiped.values())
    if config.seed_mode() == "clean":
        # sample products kept only for their old documents can go now
        from ..seed import remove_sample_catalog
        remove_sample_catalog(db, only_retired=True)
    # group the per-table counts into readable areas for the confirmation banner
    areas = {
        "sales & POS receipts": ("sales", "sale_lines", "payments", "shifts"),
        "purchase orders & GRNs": ("purchase_orders", "po_lines", "grns", "grn_lines"),
        "supplier invoices & payables": ("purchase_invoices", "purchase_invoice_lines",
                                         "payables"),
        "journals & vouchers": ("journal_entries", "journal_lines", "vouchers"),
        "sales orders & quotations": ("sales_orders", "sales_order_lines",
                                      "quotations", "quotation_lines",
                                      "customer_advances", "advance_allocations",
                                      "credit_notes"),
        "expenses & petty cash": ("expenses", "petty_cash_txs"),
        "exams, prescriptions & appointments": ("eye_exams", "visits", "contact_lens_rx",
                                                "prescriptions", "appointments",
                                                "medical_prescriptions",
                                                "medical_prescription_lines"),
        "service, warranty & insurance": ("service_tickets", "lab_jobs",
                                          "warranties", "insurance_claims"),
        "stock movements, counts & damages": ("stock_moves", "stock_counts",
                                              "damages", "serials", "transfers",
                                              "transfer_lines", "stock_requests",
                                              "stock_request_lines", "material_returns"),
        "HR, payroll & attendance": ("payroll_runs", "payslips", "leave_requests",
                                     "leave_balances", "attendance_days",
                                     "staff_loans", "staff_documents"),
        "CRM, camps & promotions": ("camps", "camp_leads", "promotions", "referrals",
                                    "cl_subscriptions", "communication_logs",
                                    "message_logs", "customer_feedback"),
        "receivables": ("receivables",),
        "commissions": ("commissions",),
    }
    summary = []
    for label, tables in areas.items():
        n = sum(wiped.get(t, 0) for t in tables)
        if n:
            summary.append(f"{label}: {n}")
    return _data_reset_page(request, user, db, reset_done=True, reset_total=total,
                            reset_summary=summary)


# legacy URLs → renamed training pages
@router.get("/reports/demo")
def demo_confirm(request: Request, user=Depends(auth.require_user)):
    return redirect("/reports/training")


@router.post("/reports/demo/run")
async def demo_run(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    return await training_load(request, user, db)


# ------------------------------------------------------- ad-hoc report builder
ADHOC_DATASETS = {
    "sales": {
        "label": "Sales (invoices)",
        "model": "Sale",
        "columns": {
            "date": ("Sold on", "created_at"),
            "shop": ("Shop id", "shop_id"),
            "payment": ("Payment method", "payment_method"),
            "status": ("Status", "status"),
            "subtotal": ("Subtotal", "subtotal"),
            "tax": ("Tax", "tax"),
            "total": ("Total", "total"),
            "cost": ("COGS", "cost_total"),
        },
    },
    "expenses": {
        "label": "Expense vouchers",
        "model": "Expense",
        "columns": {
            "date": ("Spent on", "spent_on"),
            "shop": ("Shop id", "shop_id"),
            "category": ("Category", "category"),
            "vendor": ("Vendor", "vendor"),
            "pay_method": ("Paid by", "pay_method"),
            "amount": ("Amount", "amount"),
            "tax": ("VAT", "tax_amount"),
        },
    },
    "payroll": {
        "label": "Payslips",
        "model": "Payslip",
        "columns": {
            "date": ("Date", "created_at"),
            "shop": ("Shop id", "shop_id"),
            "gross": ("Gross", "gross"),
            "gosi": ("GOSI", "gosi"),
            "deductions": ("Deductions", "deductions"),
            "net": ("Net pay", "net"),
        },
    },
    "journal": {
        "label": "Journal lines",
        "model": "JournalLine",
        "columns": {
            "account": ("Account", "account_id"),
            "entry": ("Entry", "entry_id"),
            "debit": ("Debit", "debit"),
            "credit": ("Credit", "credit"),
            "shop": ("Shop id", "shop_id"),
        },
    },
    "stock": {
        "label": "Stock movements",
        "model": "StockMove",
        "columns": {
            "date": ("Date", "moved_at"),
            "shop": ("Shop id", "shop_id"),
            "product": ("Product", "product_id"),
            "qty": ("Qty", "qty"),
            "kind": ("Movement", "reason"),
        },
    },
}

ADHOC_AGGS = ("sum", "count", "avg", "max", "min")


def _adhoc_model(name: str):
    from ..models import (Expense, JournalLine, Payslip, SaleLine, StockMove)
    return {"Sale": Sale, "Expense": Expense, "Payslip": Payslip,
            "JournalLine": JournalLine, "StockMove": StockMove}[name]


@router.get("/reports/builder")
def adhoc_builder(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager", "accountant"):
        raise HTTPException(403, "Not allowed")
    first = next(iter(ADHOC_DATASETS.values()))
    return render(request, "report_builder.html", {
        "user": user,
        "datasets": [(k, v["label"]) for k, v in ADHOC_DATASETS.items()],
        "columns": first["columns"], "ds_key": next(iter(ADHOC_DATASETS)),
        "group_keys": [], "agg_col": "total", "agg_fn": "sum",
        "from_s": "", "to_s": "",
        "page_title": "Ad-hoc Report Builder",
    })


@router.post("/reports/builder/run")
async def adhoc_run(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    """Group-by report builder: pick a dataset, group keys, an aggregation and
    optional date range. Runs a safe grouped query — no free-form SQL."""
    if user.role not in ("admin", "manager", "accountant"):
        raise HTTPException(403, "Not allowed")
    form = await request.form()
    ds_key = str(form.get("dataset", "sales"))
    if ds_key not in ADHOC_DATASETS:
        raise HTTPException(400, "Unknown dataset")
    ds = ADHOC_DATASETS[ds_key]
    model = _adhoc_model(ds["model"])
    cols = ds["columns"]

    group_keys = [k for k in form.getlist("group_by") if k in cols]
    agg_col = str(form.get("agg_col", "total"))
    agg_fn = str(form.get("agg_fn", "sum"))
    if agg_col not in cols:
        agg_col = list(cols)[-1]
    if agg_fn not in ADHOC_AGGS:
        agg_fn = "sum"

    date_col_name = str(form.get("date_col", "date"))
    since = until = None
    date_col = getattr(model, cols[date_col_name][1], None) if date_col_name in cols else None
    f, t = form.get("from", ""), form.get("to", "")
    try:
        since = parse_date(f) if f else None
        until = parse_date(t) + timedelta(days=1) if t else None
    except ValueError:
        pass

    q = db.query(model)
    if date_col is not None and since is not None:
        q = q.filter(date_col >= since)
    if date_col is not None and until is not None:
        q = q.filter(date_col < until)

    headers = [cols[k][0] for k in group_keys]
    agg_label = f"{agg_fn}({cols[agg_col][0]})"
    rows_out = []

    if not group_keys:
        rows_out.append([agg_label, _scalar_agg(q, model, cols[agg_col][1], agg_fn)])
    else:
        group_cols = [getattr(model, cols[k][1]) for k in group_keys]
        agg_expr = _agg_expr(model, cols[agg_col][1], agg_fn)
        for row in q.with_entities(*group_cols, agg_expr).group_by(*group_cols).all():
            vals = list(row[:-1])
            vals = [v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else v for v in vals]
            rows_out.append([*vals, row[-1]])
        rows_out.sort(key=lambda r: -float(r[-1] or 0))

    total = sum(float(r[-1] or 0) for r in rows_out if isinstance(r[-1], (int, float)))
    export_q = "&".join(f"gb={k}" for k in group_keys) + f"&ds={ds_key}&ac={agg_col}&af={agg_fn}"
    return render(request, "report_builder.html", {
        "user": user,
        "datasets": [(k, v["label"]) for k, v in ADHOC_DATASETS.items()],
        "columns": cols, "ds_key": ds_key,
        "group_keys": group_keys, "agg_col": agg_col, "agg_fn": agg_fn,
        "from_s": f, "to_s": t,
        "headers": headers, "agg_label": agg_label,
        "rows": rows_out[:300], "total": total, "ran": True,
        "export_q": export_q,
        "page_title": "Ad-hoc Report Builder",
    })


def _agg_expr(model, col_name: str, fn: str):
    col = getattr(model, col_name)
    return {"sum": func.sum, "avg": func.avg, "max": func.max,
            "min": func.min}[fn](col) if fn != "count" else func.count(col)


def _scalar_agg(q, model, col_name: str, fn: str):
    from sqlalchemy import func as f
    col = getattr(model, col_name)
    expr = {"sum": f.sum, "avg": f.avg, "max": f.max, "min": f.min}[fn](col) if fn != "count" else f.count(col)
    return q.with_entities(expr).scalar() or 0


@router.get("/reports/builder/export.csv")
def adhoc_export(ds: str = "sales", ac: str = "total", af: str = "sum",
                 gb: list[str] = [], user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    """CSV export of the last ad-hoc query (same grouped aggregation)."""
    import csv
    if ds not in ADHOC_DATASETS:
        raise HTTPException(400)
    d = ADHOC_DATASETS[ds]
    model = _adhoc_model(d["model"])
    cols = d["columns"]
    group_keys = [k for k in gb if k in cols] or []
    if ac not in cols:
        ac = list(cols)[-1]
    agg_expr = _agg_expr(model, cols[ac][1], af if af in ADHOC_AGGS else "sum")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([cols[k][0] for k in group_keys] + [f"{af}({cols[ac][0]})"])
    if group_keys:
        gcols = [getattr(model, cols[k][1]) for k in group_keys]
        for row in db.query(model).with_entities(*gcols, agg_expr).group_by(*gcols).all():
            vals = [v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else v for v in row[:-1]]
            w.writerow([*vals, row[-1]])
    else:
        w.writerow([_scalar_agg(db.query(model), model, cols[ac][1], af)])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename=adhoc_{ds}.csv"})
