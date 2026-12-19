"""Shared entry rules for purchase orders and supplier bills."""
import math
import re

from sqlalchemy import func, select

from ..models import Brand, Product, PurchaseOrder, POLine, uid
from . import node, tax_categories
from .common import next_number
from .barcodes import maker_code_problem


def prefix(db, model, raw=None):
    default = "PO" if model is PurchaseOrder else "PI"
    if raw is None:
        latest = db.scalar(select(model.number).order_by(model.created_at.desc(), model.id.desc()).limit(1))
        raw = latest.split("-")[0] if latest else default
        if not re.fullmatch("[A-Z]{1,8}", raw):
            raw = default
    code = raw.strip().upper()
    if not re.fullmatch("[A-Z]{1,8}", code):
        raise ValueError("Use 1–8 letters for the purchase prefix")
    return code


def number(db, model, raw=None):
    return next_number(db, model, prefix(db, model, raw), start=0)


def context(db, model, products):
    look = tax_categories.Lookup(db)
    categories = [dict(id=c.id, name=c.name, power=c.has_power, kind=c.kind,
                       tax=round((look.tax(c) or 0) * 100, 4), hsn=c.hsn_code)
                  for c in look.active if c.kind and (model is not PurchaseOrder or c.kind != "service")]
    items = []
    for p in products:
        cat = look.category(p)
        items.append(dict(id=p.id, name=p.name, sku=p.sku, category_id=cat.id if cat else 0,
                          cost=p.cost, sales_rate=p.price, tax_rate=round(p.tax_rate * 100, 4),
                          hsn_code=look.hsn(p), brand=p.brand.name if p.brand else "",
                          model=p.model, colour=p.colour, size=p.size, barcode=p.barcode, active=p.active))
    return dict(categories=categories, items=items, purchase_number=number(db, model),
                invoice=model is not PurchaseOrder, can_create=not node.is_shop())


def resolve_lines(db, lines, *, invoice=False):
    """Create new catalogue items in the document transaction. Never receive stock here."""
    look = tax_categories.Lookup(db)
    created = {}
    for row in lines:
        if not isinstance(row, dict):
            raise ValueError("Invalid product line")
        # Only stock requests can attach fulfilment references to a PO line.
        for ref in ("source_so_line_id", "request_line_id"):
            row.pop(ref, None)
        for k in ("qty", "unit_cost", "sales_rate", "discount", "tax_rate"):
            v = float(row.get(k) or 0)
            if not math.isfinite(v) or v < 0 or (k == "qty" and not v) or (k in ("tax_rate", "discount") and v > 100):
                raise ValueError("Check quantity, cost, MRP, discount and GST")
        for k in ("rx_sph", "rx_cyl", "rx_axis", "rx_add"):
            if row.get(k) not in (None, ""):
                v = float(row[k])
                if not math.isfinite(v) or (k == "rx_axis" and not 0 <= v <= 180):
                    raise ValueError("Check the lens powers and axis")
        if row.get("unit_cost") is None:
            row.pop("unit_cost", None)
        if invoice:
            row["discount"] = row.get("discount") or 0
        if row.get("product_id"):
            p = db.get(Product, int(row["product_id"]))
            if not p:
                raise ValueError("Product no longer exists")
            row["product_id"] = p.id
            if invoice and row.get("tax_rate") is None:
                row["tax_rate"] = round(p.tax_rate * 100, 4)
            continue
        if node.is_shop():
            raise ValueError("New catalogue products must be entered at Head Office")
        cat = look.by_id.get(int(row.get("category_id") or 0))
        name = str(row.get("name") or "").strip()
        if not cat or not cat.active or not cat.kind or (cat.kind == "service" and not invoice) or not name or len(name) > 160:
            raise ValueError("Choose a stock category and enter a product name")
        fields = {k: str(row.get(k) or "").strip() for k in ("brand", "model", "colour", "size", "barcode")}
        key = (cat.id, name.casefold(), *fields.values())
        if invoice and row.get("tax_rate") is None:
            row["tax_rate"] = round((look.tax(cat) or 0) * 100, 4)
        if key in created:
            row["product_id"] = created[key]
            continue
        problem = maker_code_problem(db, fields["barcode"])
        if problem:
            raise ValueError(problem)
        brand = None
        brand_name = fields.pop("brand")
        if brand_name:
            brand = db.scalar(select(Brand).where(func.lower(Brand.name) == brand_name.lower()))
            if not brand:
                brand = Brand(name=brand_name)
                db.add(brand)
        cost = float(row.get("unit_cost") or 0)
        if invoice and row.get("cost_includes_tax") is not True:
            cost *= 1 + float(row["tax_rate"]) / 100
        p = Product(sku="BUY-" + uid()[:16].upper(), name=name, brand=brand,
                    price=float(row.get("sales_rate") or 0), cost=round(cost, 2),
                    hsn_code=tax_categories.check_hsn(row.get("hsn_code")) or cat.hsn_code, **fields)
        if look.tax(cat) is None:
            raise ValueError("Configure GST for this category first")
        tax_categories.set_category(db, p, cat, look, None)
        db.add(p)
        db.flush()
        row["product_id"] = created[key] = p.id


def available(db, shop_id):
    return db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(PurchaseOrder.shop_id == shop_id,
                      PurchaseOrder.status.in_(("submitted", "partial", "received", "closed")))
                      .order_by(PurchaseOrder.created_at.desc())).all()


def quantities(db, po):
    return dict(db.execute(select(POLine.product_id, func.sum(POLine.qty))
                           .where(POLine.po_id == po.id).group_by(POLine.product_id)).all())
