"""What the printed bills share: the RE / LE power box and the order bill's rows.

The layout follows the work order the shops printed before: header, customer
box, a ruled item table, totals, then the powers per eye with distance (DV)
and near (NV)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Customer, Prescription, Product, SalesOrder, SalesOrderLine, Shop
from . import special_orders
from .tax_categories import Lookup


def _power(v) -> str:
    return "" if v is None else f"{v:+.2f}"


def eye_rows(sph, cyl, axis, add) -> dict:
    """The DV and NV rows of one eye. Near is the distance power plus the ADD."""
    turn = [_power(cyl) if cyl else "", f"{axis:g}" if axis is not None and cyl else ""]
    dv = ["" if sph is None and not cyl else _power(sph or 0.0), *turn]
    nv = [_power((sph or 0.0) + add), *turn] if add else ["", "", ""]
    return {"dv": dv, "nv": nv}


def rx_boxes(lines, rx: Prescription | None = None) -> list[dict]:
    """One box (right and left eye) per pair of lenses, from the powers on the
    lines; from the prescription when no line has any. [{re, le, lines}]"""
    boxes: list[dict] = []
    for n, l in enumerate(lines, 1):
        vals = (l.rx_sph, l.rx_cyl, l.rx_axis, l.rx_add)
        if all(v is None for v in vals):
            continue
        row = eye_rows(*vals)
        eyes = {"od": ("re",), "os": ("le",)}.get((l.rx_eye or "").lower(), ("re", "le"))
        # two items made to the same powers (two boxes of contact lenses) share a box
        box = (next((b for b in boxes if all(b[e] == row for e in eyes)), None)
               or next((b for b in boxes if all(b[e] is None for e in eyes)), None))
        if box is None:
            box = {"re": None, "le": None, "lines": []}
            boxes.append(box)
        for e in eyes:
            box[e] = row
        box["lines"].append(n)
    if not boxes and rx is not None:
        re = eye_rows(rx.right_sphere, rx.right_cylinder, rx.right_axis, rx.right_add)
        le = eye_rows(rx.left_sphere, rx.left_cylinder, rx.left_axis, rx.left_add)
        boxes.append({"re": re, "le": le, "lines": []})
    return boxes


def pd_of(lines, rx: Prescription | None) -> str:
    """The PD on the lens lines (special order details first), else the prescription's."""
    for l in lines:
        got = special_orders.details_of(getattr(l, "special_details", "")).get("ipd") or getattr(l, "rx_pd", "")
        if got:
            return str(got)
    return f"{rx.pd:g}" if rx is not None and rx.pd else ""


def order_bill(db: Session, order: SalesOrder) -> dict:
    """Everything the two copies of a sales order bill show."""
    from .india import split_gst
    from .orders import disc_in_lines, order_money
    lines = list(db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)
                            .order_by(SalesOrderLine.id)).scalars())
    rx = db.get(Prescription, order.prescription_id) if order.prescription_id else None
    cust = db.get(Customer, order.customer_id) if order.customer_id else None
    shop = db.get(Shop, order.shop_id)
    rows, look = [], Lookup(db)
    for l in lines:
        p = db.get(Product, l.product_id) if l.product_id else None
        cat = p.category.name if p is not None and p.category else ""
        name, brand = (l.description or "").strip(), (l.brand or "").strip()
        full = name if not brand or name.lower().startswith(brand.lower()) else f"{brand} {name}"
        rows.append({
            "l": l, "full": full, "short": " ".join(x for x in (cat, brand) if x) if brand else full,
            "amount": round((l.qty or 0) * (l.unit_price or 0), 2),
            "details": special_orders.summary(l.special_details, brand=False) if l.special_details else "",
            "hsn": l.hsn_code or look.hsn(p), "gst": round((l.tax_rate or 0) * 100, 2)})
    money = order_money(db, order)
    seller_state = (shop.state if shop else "") or "Kerala"
    gross = round(sum(r["amount"] for r in rows), 2)
    disc = round(sum(l.discount or 0 for l in lines) + (0 if disc_in_lines(order) else order.discount or 0), 2)
    return {"rows": rows, "cust": cust, "shop": shop, "rx": rx,
            "boxes": rx_boxes(lines, rx), "pd": pd_of(lines, rx),
            "gross": gross, "disc": disc, "money": money,
            "gst": split_gst(order.tax or 0, seller_state, (cust.state if cust else "") or seller_state),
            "incl": bool(lines) and all(l.incl_tax for l in lines)}
