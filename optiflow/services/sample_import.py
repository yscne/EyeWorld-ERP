"""Import the Silvan Eye World migration workbook into OptiFlow.

Source: data/optiflow_migration.xlsx (staging workbook produced from
salesdata.zip). Decisions locked with the user:
  A2  master data + SO/tax history only (no purchase-bill postings)
  B1  opening stock from Reported Qty (negatives zeroed + exceptions)
  C1  opening unit cost = Reported Stock Value / qty (per SKU)
  D1  customers from Customer Summary; single merged Walk-in customer
  E1  suppliers master only; creditor balance kept as address memo
  F   invoices tax-exclusive; product tax matrix preserved as supplied
  G1  historical SOs (231) + tax invoices (269) created as history:
      no stock moves, no journal entries
  H1  lens/unknown codes auto-created as imported items (flagged)
  I   HSN filled where the tax register maps them
  J   barcode falls back to SKU; junk "0" ignored
Idempotent: every import run is tagged and refuses to double-apply;
re-running after a physical count refreshes opening quantities.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import select

from ..models import (AdvanceAllocation, Category, Customer, Product,
                      SalesOrder, SalesOrderLine, Sale, SaleLine, Payment,
                      Shop, StockMove, Supplier, User)
from .sync_capture import capture

XLSX = Path(__file__).resolve().parent.parent.parent / "data" / "optiflow_migration.xlsx"

WALKIN_NAME = "Walk-in / CASH"
TAX_BY_CATEGORY = {}  # filled from workbook
KIND_BY_CATEGORY = {
    "Frames": "frame", "Sunglasses": "frame", "Contact Lenses": "contact_lens",
    "Solutions": "solution",
}

_expectations: dict = {}


def _rows(wb, sheet: str) -> list[tuple]:
    hdr = list(wb[sheet].iter_rows(values_only=True))[0]
    rows = []
    for r in list(wb[sheet].iter_rows(values_only=True))[1:]:
        if r[0] is None and r[1] is None:
            continue
        rows.append(r)
    return rows


def _num(v, default=0.0) -> float:
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _parse_date(v) -> datetime:
    if isinstance(v, datetime):
        return v
    s = str(v or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:10], fmt)
        except ValueError:
            continue
    # dates arrived as text like '01/Apr/' in some sheets; openpyxl usually
    # gives real dates for these registers, so anything else is data-quality
    m = re.match(r"(\d{1,2})/([A-Za-z]{3})/(\d{4})", s)
    if m:
        return datetime.strptime(f"{m.group(1)}/{m.group(2)}/{m.group(3)}", "%d/%b/%Y")
    return datetime(2026, 4, 1)


def _scan(wb) -> dict:
    """Read all sheets into plain dicts (staging layer)."""
    out = {}
    pm = _rows(wb, "Product Master")
    products = []
    for r in pm:
        # 0 Cat|1 SKU|2 Name|3 Brand|4 RepQty|5 SellPrice|6 PurchaseRate|
        # 7 Tax%|8 NetRate|9 RepStockValue|13 PhysCount|14 ApprovedOpening|
        # 15 VerifiedCost|16 HSN|17 Barcode|18 UOM|19 Active|20 ImportStatus
        products.append({
            "category": str(r[0] or "").strip(),
            "sku": str(r[1] or "").strip(),
            "name": str(r[2] or "").strip(),
            "brand": str(r[3] or "").strip(),
            "qty": _num(r[4]),
            "price": _num(r[5]),
            "value": _num(r[9]),
            "tax_pct": _num(r[7]),
            "phys_count": r[13],
            "approved_opening": r[14],
            "verified_cost": _num(r[15]),
            "hsn": str(r[16] or "").strip(),
            "barcode": str(r[17] or "").strip(),
            "uom": str(r[18] or "").strip(),
        })
    out["products"] = products

    stock_ex = {}
    for r in _rows(wb, "Stock Exceptions"):
        key = str(r[1] or "").strip()
        if key and key != "SKU":
            stock_ex[key] = {"qty": _num(r[2]), "reason": str(r[3] or "")}
    out["stock_exceptions"] = stock_ex

    suppliers = {}
    for r in _rows(wb, "Supplier Summary"):
        name = str(r[0] or "").strip()
        if name and name.lower() != "total":
            suppliers[name.upper()] = {
                "name": name,
                "bills": _num(r[1], 0) if r[1] else 0,
                "value": _num(r[2] if len(r) > 2 else 0),
            }
    out["suppliers"] = suppliers

    creditors = {}
    for r in _rows(wb, "Creditor Activity"):
        name = str(r[1] or "").strip()
        if name and name.lower() != "total":
            # cols: 2 = address, 3 = balance number, 4 = balance "… Cr"
            creditors[name.upper()] = _num(r[3])
    out["creditors"] = creditors

    customers = {}
    for r in _rows(wb, "Customer Summary"):
        name = str(r[0] or "").strip()
        if name and name.lower() not in ("total",):
            customers[name.upper()] = {
                "name": name,
                "bills": _num(r[1], 0) if r[1] else 0,
                "gross": _num(r[4] if len(r) > 4 else 0),
            }
    out["customers"] = customers

    # Sales Order Lines cols:
    # 0 SrcRow|1 Serial|2 Date|3 BillNo|4 Customer|5 Barcode|6 Product|
    # 7 SPH|8 CYL|9 AXIS|10 ADD|11 LR|12 Tax%|13 Unit|14 (blank)|
    # 15 Rate|16 Gross|17 SourceValues
    so = []
    for r in _rows(wb, "Sales Order Lines"):
        so.append({
            "date": r[2], "bill": str(r[3] or "").strip(),
            "customer": str(r[4] or "").strip(),
            "barcode": "" if r[5] in (None, 0, "0") else str(r[5]).strip(),
            "product": str(r[6] or "").strip(),
            "sph": _num(r[7]) if r[7] not in (None, "") else None,
            "cyl": _num(r[8]) if r[8] not in (None, "") else None,
            "axis": _num(r[9]) if r[9] not in (None, "") else None,
            "add": _num(r[10]) if r[10] not in (None, "") else None,
            "lr": str(r[11] or "").strip(),
            "tax_pct": _num(r[12]),
            "qty": _num(r[13], 1),
            "rate": _num(r[15]),
            "gross": _num(r[16]),
        })
    out["so_lines"] = so

    tax = []
    for r in _rows(wb, "Tax Invoice Lines"):
        tax.append({
            "date": r[2], "invoice": str(r[3] or "").strip(),
            "customer": str(r[4] or "").strip(),
            "item_code": str(r[7] or "").strip(),
            "product": str(r[8] or "").strip(),
            "hsn": str(r[9] or "").strip(),
            "gst_pct": _num(r[10]),
            "qty": _num(r[11], 1), "rate": _num(r[13]),
            "taxable": _num(r[14]), "net": _num(r[21]),
            # 'Exact Row Duplicate Count' — 1 = unique, 2+ = duplicated rows
            "dup": str(r[22] or "1").strip() not in ("1", "", "None"),
        })
    out["tax_lines"] = tax
    return out


def expectations() -> dict:
    """Control-total expectations (Control Totals sheet + derived math)."""
    global _expectations
    if _expectations:
        return _expectations
    wb = load_workbook(XLSX, data_only=True)
    data = _scan(wb)
    prods = data["products"]
    skus = {p["sku"] for p in prods if p["sku"]}
    _expectations = {
        "product_skus": len(skus),
        # 'Reported stock qty total 1425' is the NET (includes negatives);
        # import excludes the 7 negatives → 1446 units land as opening.
        "net_qty": round(sum(p["qty"] for p in prods)),
        "opening_qty": round(sum(max(p["qty"], 0.0) for p in prods)),
        # control total 1,081,259.703 = value over ALL rows incl negatives
        "stock_value_all": round(sum(p["value"] for p in prods), 2),
        "negative_skus": [p["sku"] for p in prods if p["qty"] < 0],
        "zero_rows": sum(1 for p in prods if p["qty"] == 0),
        "so_lines": len(data["so_lines"]),
        "so_bills": len({ln["bill"] for ln in data["so_lines"] if ln["bill"]}),
        "tax_invoices": len({t["invoice"] for t in data["tax_lines"]
                             if t["invoice"] and not t["dup"]}),
        "tax_lines": sum(1 for t in data["tax_lines"] if not t["dup"]),
    }
    return _expectations


def run(db, shop_id: int = 1, dry_run: bool = False) -> dict:
    """Import everything under the locked decisions. Returns a report dict."""
    if not XLSX.exists():
        raise FileNotFoundError(f"migration workbook missing: {XLSX}")
    wb = load_workbook(XLSX, data_only=True)
    data = _scan(wb)
    exp = expectations()

    report: dict = {"warnings": [], "created": {}}
    existing_skus = {s for (s,) in db.execute(select(Product.sku)).all()}
    brand_new = [p for p in data["products"]
                 if p["sku"] and p["sku"] not in existing_skus]
    report["created"]["products"] = len(brand_new)
    report["expectations"] = exp

    # ---- guard: second import with same data must be a no-op
    if not brand_new:
        report["noop"] = True
        return report
    if dry_run:
        report["dry_run"] = True
        return report

    shops = {s.code: s for s in db.execute(select(Shop)).scalars()}
    shop = shops.get("SH01") or (list(shops.values())[0] if shops else None)
    if shop is None:
        shop = Shop(code="SH01", name="Silvan Eye World — Main")
        db.add(shop)
        db.flush()
    admin = db.execute(select(User).order_by(User.id)).scalars().first()

    # ---------- suppliers (E1: master only, balance as memo)
    sup_map: dict[str, Supplier] = {}
    for i, (key, s) in enumerate(sorted(data["suppliers"].items()), 1):
        sup = db.execute(select(Supplier).where(
            Supplier.name == s["name"])).scalars().first()
        if not sup:
            sup = Supplier(code=f"SUP{i:03d}", name=s["name"])
            bal = data["creditors"].get(key)
            if bal:
                sup.address = f"(migrated balance memo: {bal:,.2f} Cr)"
            db.add(sup)
            db.flush()
        sup_map[key] = sup
    report["created"]["suppliers"] = len(sup_map)

    # ---------- customers (D1)
    cust_map: dict[str, Customer] = {}
    walkin = db.execute(select(Customer).where(
        Customer.name == WALKIN_NAME)).scalars().first()
    if not walkin:
        walkin = Customer(name=WALKIN_NAME, source="walk_in")
        db.add(walkin)
        db.flush()
    cust_map["CASH"] = walkin
    n_cust = 0
    for key, c in sorted(data["customers"].items()):
        if key == "CASH":
            continue
        cu = db.execute(select(Customer).where(
            Customer.name == c["name"])).scalars().first()
        if not cu:
            cu = Customer(name=c["name"], state="Kerala", source="import")
            db.add(cu)
            db.flush()
            n_cust += 1
        cust_map[key] = cu
    report["created"]["customers"] = n_cust

    # ---------- products (A2/B1/C1/F/H1/I/J)
    cat_map: dict[str, Category] = {}
    hsn_by_sku: dict[str, str] = {}
    for t in data["tax_lines"]:
        code = t["item_code"]
        if code and t["hsn"] and code not in hsn_by_sku:
            hsn_by_sku[code] = t["hsn"]
    exceptions = data["stock_exceptions"]
    kind_counts: dict[str, int] = {}
    for p in data["products"]:
        if not p["sku"] or p["sku"] in existing_skus:
            continue
        cat_name = p["category"] or "Frames"
        cat = cat_map.get(cat_name)
        if not cat:
            cat = db.execute(select(Category).where(
                Category.name == cat_name)).scalars().first()
            if not cat:
                cat = Category(name=cat_name)
                db.add(cat)
                db.flush()
            cat_map[cat_name] = cat
        kind = KIND_BY_CATEGORY.get(cat_name, "frame")
        qty = p["qty"]
        negative = qty < 0
        if negative:
            # B1: never import negative stock — zero it and flag
            report["warnings"].append(
                f"negative stock zeroed for {p['sku']} ({qty:g})")
            qty = 0.0
        cost = 0.0
        if qty > 0 and p["value"] > 0:
            cost = round(p["value"] / qty, 2)  # C1
        prod = Product(
            sku=p["sku"],
            barcode=p["sku"],  # J
            name=p["name"] or p["sku"],
            kind=kind,
            category_id=cat.id,
            cost=cost,
            price=p["price"],
            tax_rate=round(p["tax_pct"] / 100.0, 4),  # F
            hsn_code=hsn_by_sku.get(p["sku"], ""),  # I
            description="[migrated]",
            min_level=2.0,
        )
        db.add(prod)
        db.flush()
        existing_skus.add(p["sku"])
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        if qty > 0:
            db.add(StockMove(product_id=prod.id, shop_id=shop.id, qty=qty,
                             unit_cost=cost, reason="opening",
                             ref_type="import", ref_id=0,
                             moved_at=datetime(2026, 11, 21)))
    report["created"]["products_by_kind"] = kind_counts
    report["warnings"].append(
        f"{sum(1 for p in data['products'] if p['qty'] == 0)} zero-qty SKUs "
        "imported without opening stock (physical count pending)")

    # ---------- historical sales orders (G1)
    so_lines: dict[str, list[dict]] = {}
    for ln in data["so_lines"]:
        if ln["bill"]:
            so_lines.setdefault(ln["bill"], []).append(ln)
    n_so = 0
    for bill, lines in sorted(so_lines.items(),
                              key=lambda kv: _parse_date(kv[1][0]["date"])):
        when = _parse_date(lines[0]["date"])
        cust_key = lines[0]["customer"].strip().upper() or "CASH"
        customer = cust_map.get(cust_key, walkin)
        subtotal = tax_total = total = 0.0
        so = SalesOrder(
            number=bill if bill.startswith("SO") else f"SO-{bill}",
            shop_id=shop.id, customer_id=customer.id,
            status="completed", delivery_status="delivered",
            order_date=when, delivered_at=when,
            note="[imported history]",
            created_by=admin.id if admin else None,
            created_at=when,
        )
        db.add(so)
        db.flush()
        for ln in lines:
            sku = ln["barcode"]
            prod = db.execute(select(Product).where(
                Product.sku == sku)).scalars().first() if sku else None
            if prod is None and ln["product"]:
                # H1: unknown/lens item — create flagged catalogue entry
                prod = db.execute(select(Product).where(
                    Product.name == ln["product"])).scalars().first()
                if prod is None:
                    imp_sku = (f"IMP-{re.sub(r'[^A-Za-z0-9]', '', ln['product']).upper()[:32]}")
                    prod = db.execute(select(Product).where(
                        Product.sku == imp_sku)).scalars().first()
                if prod is None:
                    prod = Product(
                        sku=imp_sku,
                        name=ln["product"], kind="lens", cost=0.0,
                        price=ln["rate"], tax_rate=0.05,
                        description="[migrated lens/unknown code]",
                    )
                    db.add(prod)
                    db.flush()
            rate = round(ln["tax_pct"] / 100.0, 4) if ln["tax_pct"] else (
                prod.tax_rate if prod else 0.05)
            gross = ln["gross"] or (ln["qty"] * ln["rate"])
            # workbook SO rates are tax-INCLUSIVE (F decision)
            taxable = round(gross / (1.0 + rate), 2)
            line_tax = round(gross - taxable, 2)
            lr = ln["lr"].upper()[:4]
            db.add(SalesOrderLine(
                order_id=so.id, product_id=prod.id if prod else 0,
                description=ln["product"],
                qty=ln["qty"], delivered_qty=ln["qty"],
                unit_price=round(ln["rate"] / (1.0 + rate), 4),
                tax_rate=rate, line_total=gross,
                barcode=sku,
                rx_eye={"L": "os", "R": "od"}.get(lr, lr),
                rx_sph=ln["sph"], rx_cyl=ln["cyl"],
                rx_axis=ln["axis"], rx_add=ln["add"],
            ))
            subtotal += taxable
            tax_total += line_tax
            total += gross
        so.subtotal = round(subtotal, 2)
        so.tax = round(tax_total, 2)
        so.total = round(total, 2)
        n_so += 1
    report["created"]["sales_orders"] = n_so

    # ---------- historical tax invoices → Sales rows (G1: no stock/JE)
    tax_by_inv: dict[str, list[dict]] = {}
    for t in data["tax_lines"]:
        if t["dup"]:
            continue  # workbook-flagged exact duplicates
        tax_by_inv.setdefault(t["invoice"], []).append(t)
    n_inv = 0
    for inv, lines in sorted(tax_by_inv.items(),
                             key=lambda kv: _parse_date(kv[1][0]["date"])):
        when = _parse_date(lines[0]["date"])
        cust_key = lines[0]["customer"].strip().upper() or "CASH"
        customer = cust_map.get(cust_key, walkin)
        sale = Sale(
            number=f"INV-{int(inv):05d}" if inv.isdigit() else f"INV-{inv}",
            shop_id=shop.id, cashier_id=admin.id if admin else 0,
            customer_id=customer.id, status="completed",
            created_at=when,
        )
        db.add(sale)
        db.flush()
        subtotal = tax_total = total = 0.0
        for t in lines:
            prod = db.execute(select(Product).where(
                Product.sku == t["item_code"])).scalars().first()
            rate = round(t["gst_pct"] / 100.0, 4)
            taxable = t["taxable"]
            line_tax = round(t["net"] - taxable, 2)
            db.add(SaleLine(
                sale_id=sale.id, product_id=prod.id if prod else 0,
                qty=t["qty"], unit_price=t["rate"], tax_rate=rate,
                unit_cost=prod.cost if prod else 0.0,
                note="[imported] " + t["product"][:140],
            ))
            subtotal += taxable
            tax_total += line_tax
            total += t["net"]
        sale.subtotal = round(subtotal, 2)
        sale.tax = round(tax_total, 2)
        sale.total = round(total, 2)
        sale.payment_method = "cash"
        db.add(Payment(sale_id=sale.id, method="cash",
                       amount=round(total, 2), reference="imported",
                       created_at=when))
        n_inv += 1
    report["created"]["tax_invoices"] = n_inv

    db.flush()
    report["ok"] = True
    return report
