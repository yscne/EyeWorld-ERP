"""Report data builders + Excel/PDF export helpers."""
from __future__ import annotations

import io
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .accounting import pnl
from .common import stock_map
from ..models import Category, Product, Sale, SaleLine, StockMove


def top_products(db: Session, since, limit=10):
    rows = db.execute(
        select(SaleLine.product_id, func.sum(SaleLine.qty).label("qty"),
               func.sum(SaleLine.qty * SaleLine.unit_price - SaleLine.discount).label("rev"))
        .join(Sale, SaleLine.sale_id == Sale.id)
        .where(Sale.created_at >= since, Sale.ref_sale_id == None)  # noqa: E711
        .group_by(SaleLine.product_id)
        .order_by(func.sum(SaleLine.qty * SaleLine.unit_price - SaleLine.discount).desc())
        .limit(limit)
    ).all()
    out = []
    for pid, qty, rev in rows:
        p = db.get(Product, pid)
        out.append({"name": p.name if p else f"#{pid}", "sku": p.sku if p else "",
                    "qty": qty, "revenue": round(rev or 0, 2)})
    return out


def slow_movers(db: Session, since, limit=10):
    qty = stock_map(db)
    sold_ids = {r[0] for r in db.execute(
        select(SaleLine.product_id).join(Sale, SaleLine.sale_id == Sale.id)
        .where(Sale.created_at >= since)
    ).all()}
    prods = db.execute(select(Product).where(Product.active == True)).scalars().all()  # noqa: E712
    out = []
    for p in prods:
        if p.id in sold_ids:
            continue
        stock = qty.get(p.id, 0.0)
        if stock > 0:
            out.append({"name": p.name, "sku": p.sku, "stock": stock,
                        "value": round(stock * p.cost, 2)})
    out.sort(key=lambda r: -r["value"])
    return out[:limit]


# --------------------------------------------------------------- exports
def sales_workbook(db: Session) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Sale", "Date", "Shop", "Customer", "Subtotal", "Tax", "Total", "Cost", "Margin"])
    head_fill = PatternFill("solid", fgColor="0F766E")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
    from ..models import Customer, Shop
    shops = {s.id: s.code for s in db.execute(select(Shop)).scalars()}
    custs = {c.id: c.name for c in db.execute(select(Customer)).scalars()}
    for s in db.execute(select(Sale).order_by(Sale.id)).scalars():
        ws.append([s.number, s.created_at.strftime("%d/%m/%Y %H:%M"),
                   shops.get(s.shop_id, s.shop_id),
                   custs.get(s.customer_id, "Walk-in"),
                   s.subtotal, s.tax, s.total, s.cost_total,
                   round(s.subtotal - s.cost_total, 2)])
    for col, w in zip("ABCDEFGHI", [14, 18, 10, 22, 10, 10, 12, 10, 12]):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf


def inventory_workbook(db: Session) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Inventory"
    ws.append(["SKU", "Product", "Kind", "Cost", "Price", "Stock", "Stock Value", "Min Level"])
    head_fill = PatternFill("solid", fgColor="0F766E")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
    qty = stock_map(db)
    for p in db.execute(select(Product).order_by(Product.sku)).scalars():
        s = qty.get(p.id, 0.0)
        ws.append([p.sku, p.name, p.kind, p.cost, p.price, s,
                   round(s * p.cost, 2), p.min_level])
    for col, w in zip("ABCDEFGH", [18, 34, 12, 10, 10, 10, 12, 10]):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf


def pnl_pdf(data: dict) -> io.BytesIO:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="Profit & Loss")
    styles = getSampleStyleSheet()
    story = [Paragraph("Profit & Loss Statement", styles["Title"]),
             Paragraph(f"Generated {datetime.utcnow().strftime('%d/%m/%Y %H:%M')} — OptiFlow", styles["Normal"]),
             Spacer(1, 14)]
    rows = [["Account", "Type", "Balance"]]
    for r in data["rows"]:
        rows.append([f'{r["code"]} {r["name"]}', r["type"], f'{r["balance"]:,.2f}'])
    rows.append(["", "", ""])
    rows.append(["Net Profit", "", f'{data["net_profit"]:,.2f}'])
    t = Table(rows, colWidths=[260, 90, 120])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("ALIGN", (2, 0), (2, -1), "RIGHT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
    ]))
    story += [t]
    doc.build(story)
    buf.seek(0)
    return buf


def datewise_stock(db: Session, shop_id: int | None, since, until,
                   category_id: int | None = None,
                   stock_filter: str = "all",
                   brand_id: int | None = None,
                   barcode: str = "") -> list[dict]:
    """Stock Report [Date Wise] like the sample: opening, purchase rtn,
    purchase, sales, sales return, closing + rates and values per product.

    Closing ties back to the stock ledger: opening + every move in the window.
    stock_filter: all | with (qty > 0) | zero (qty == 0) | minus (qty < 0) —
    evaluated on closing stock. brand_id filters by manufacturer; barcode
    searches the product barcode/SKU (doc image 3: BarCodes column +
    Manufacturer dropdown + Bar Code Search).
    """
    prods = db.execute(select(Product).order_by(Product.name)).scalars().all()
    if brand_id:
        prods = [p for p in prods if p.brand_id == brand_id]
    bc = (barcode or "").strip().lower()
    if bc:
        from .barcodes import resolve
        hit = resolve(db, bc)
        if hit is not None and hit.product is not None and hit.lens is None:
            prods = [p for p in prods if p.id == hit.product.id]
        else:
            prods = [p for p in prods
                     if bc in (p.barcode or "").lower() or bc in (p.sku or "").lower()
                     or bc in (p.item_no or "")]
    cats = {c.id: c for c in db.execute(select(Category)).scalars()}
    by_cat: dict[int, list[Product]] = {}
    for p in prods:
        if category_id:
            c = cats.get(p.category_id)
            if not c:
                continue
            if c.id != category_id and c.parent_id != category_id:
                continue
        by_cat.setdefault(p.category_id or 0, []).append(p)
    if not by_cat:
        return []

    pids = [p.id for ps in by_cat.values() for p in ps]
    q = select(StockMove).where(StockMove.product_id.in_(pids))
    if shop_id:
        q = q.where(StockMove.shop_id == shop_id)
    moves = db.execute(q.order_by(StockMove.moved_at)).scalars().all()

    PUR_IN = {"grn", "transfer_in", "opening"}

    def cat_name(pid0):
        c = cats.get(pid0)
        if not c:
            return "", ""
        parent = cats.get(c.parent_id)
        return (parent.name if parent else ""), c.name

    rows: dict[int, dict] = {}
    for m in moves:
        r = rows.setdefault(m.product_id, {
            "opening": 0.0, "purchase": 0.0, "purchase_rtn": 0.0,
            "sales": 0.0, "sales_return": 0.0, "other": 0.0,
        })
        ts = m.moved_at
        if ts < since:            # before the window → everything is opening
            r["opening"] += m.qty
            continue
        if ts > until:            # after the window → not part of this report
            continue
        if m.reason in PUR_IN:
            r["purchase"] += m.qty
        elif m.reason == "sale":
            r["sales"] += abs(m.qty)
        elif m.reason == "refund":
            r["sales_return"] += m.qty
        else:  # adjust | transfer_out | transfer_in | damage_reversal | dispose
            r["other"] += m.qty

    out = []
    for p in sorted((p for ps in by_cat.values() for p in ps),
                    key=lambda p: (cat_name(p.category_id or 0), p.name)):
        r = rows.get(p.id, {"opening": 0.0, "purchase": 0.0, "purchase_rtn": 0.0,
                            "sales": 0.0, "sales_return": 0.0, "other": 0.0})
        closing = round(r["opening"] + r["purchase"] - r["purchase_rtn"]
                        - r["sales"] + r["sales_return"] + r["other"], 2)
        if stock_filter == "with" and closing <= 0:
            continue
        if stock_filter == "zero" and closing != 0:
            continue
        if stock_filter == "minus" and closing >= 0:
            continue
        parent, sub = cat_name(p.category_id or 0)
        prate = round(p.cost or 0.0, 2)
        srate = round(p.price or 0.0, 2)
        out.append({
            "product": p, "category": parent, "sub_category": sub,
            "barcode": p.barcode or "",
            "brand": (p.brand.name if p.brand else ""),
            "opening": round(r["opening"], 2),
            "purchase": round(r["purchase"], 2),
            "purchase_rtn": round(r["purchase_rtn"], 2),
            "sales": round(r["sales"], 2),
            "sales_return": round(r["sales_return"], 2),
            "other": round(r["other"], 2),
            "closing": closing,
            "purchase_rate": prate, "sales_rate": srate,
            "purchase_value": round(closing * prate, 2),
            "sales_value": round(closing * srate, 2),
        })
    return out
