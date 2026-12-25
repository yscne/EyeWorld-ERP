"""Rack numbers, and checking a rack against the books.

Each shop gives its products a rack number: one rack per product and shop.
Typing a rack number on Verify Stock lists what should be in it, one line per
product; the counted quantity is typed or scanned next to it. Finishing makes
the books match the shelf (a StockCount with its rack, posted the same way as
any other count) and keeps the sheet as a record.

"Current stock" is what should physically be there: stock sent to another shop
stays on the books until it arrives, but is no longer on the shelf.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product, ProductRack, Shop, StockCount
from . import phase7
from .barcodes import code_for
from .common import next_number, stock_map
from .reservations import held
from .stock_requests import in_transit_out

NO_RACK = "-"           # typed or picked: the products that have no rack yet
MAX_QTY = 1_000_000


def clean(raw) -> str:
    """Racks are written one way: A1, not "a 1"."""
    return re.sub(r"[^\w./-]", "", str(raw or ""), flags=re.UNICODE).upper()[:20]


def _loose(rack: str) -> str:
    return re.sub(r"(?<!\d)0+(?=\d)", "", rack)


def racks_of(db: Session, shop_id: int) -> dict[int, str]:
    """{product id: rack}. Two computers may each have added a row: the newest counts."""
    rows = db.execute(select(ProductRack).where(ProductRack.shop_id == shop_id)
                      .order_by(ProductRack.updated_at, ProductRack.id)).scalars()
    return {pid: rack for pid, rack in {r.product_id: r.rack for r in rows}.items() if rack}


def set_rack(db: Session, shop_id: int, product_ids, rack: str, user_id: int | None = None) -> int:
    """Put these products in a rack ("" takes them out). Returns how many changed."""
    rack = clean(rack)
    if rack == NO_RACK:
        rack = ""
    ids = set(db.execute(select(Product.id).where(Product.id.in_(list(product_ids)), Product.kind != "service")).scalars())
    rows: dict[int, list[ProductRack]] = {}
    for r in db.execute(select(ProductRack).where(ProductRack.shop_id == shop_id, ProductRack.product_id.in_(ids))
                        .order_by(ProductRack.updated_at, ProductRack.id)).scalars():
        rows.setdefault(r.product_id, []).append(r)
    changed = 0
    for pid in sorted(ids):
        *extra, row = rows.get(pid) or [None]
        for x in extra:
            db.delete(x)
        if (row.rack if row else "") == rack:
            continue
        if row is None:
            row = ProductRack(shop_id=shop_id, product_id=pid)
            db.add(row)
        row.rack, row.updated_by, row.updated_at = rack, user_id, datetime.utcnow()
        changed += 1
    db.flush()
    return changed


def shelf_stock(db: Session, shop_id: int) -> tuple[dict[int, float], dict[int, float]]:
    """(what should be on the shelf, what is on its way to another shop)."""
    away = in_transit_out(db, shop_id)
    have = stock_map(db, shop_id=shop_id)
    return {pid: round(have.get(pid, 0.0) - away.get(pid, 0.0), 2) for pid in {*have, *away}}, away


def find(db: Session, shop_id: int, raw) -> str:
    """The rack meant: as written, else the one that differs only in leading zeros (A1 for A01)."""
    rack = clean(raw)
    known = set(racks_of(db, shop_id).values())
    if not rack or rack == NO_RACK or rack in known:
        return rack
    close = [k for k in known if _loose(k) == _loose(rack)]
    return close[0] if len(close) == 1 else rack


def open_count(db: Session, shop_id: int, rack: str) -> StockCount | None:
    return db.execute(select(StockCount).where(StockCount.shop_id == shop_id, StockCount.rack == rack,
                                               StockCount.status == "open")
                      .order_by(StockCount.id.desc())).scalars().first()


def _sort_key(rack: str):
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", rack)]


def summary(db: Session, shop_id: int) -> list[dict]:
    """Every rack of the shop: products, pieces, last verified, count in progress.
    Products in stock without a rack come last, as NO_RACK."""
    racks = racks_of(db, shop_id)
    shelf, _ = shelf_stock(db, shop_id)
    kinds = {p.id: p for p in db.execute(select(Product)).scalars()}
    out: dict[str, dict] = {}

    def row(rack):
        return out.setdefault(rack, {"rack": rack, "products": 0, "units": 0.0, "last": None, "open": False})
    for pid, rack in racks.items():
        if pid in kinds and _listed(kinds[pid], shelf.get(pid, 0.0)):
            r = row(rack)
            r["products"], r["units"] = r["products"] + 1, round(r["units"] + shelf.get(pid, 0.0), 2)
    for pid, q in shelf.items():
        if q and pid not in racks and pid in kinds and kinds[pid].kind != "service":
            r = row(NO_RACK)
            r["products"], r["units"] = r["products"] + 1, round(r["units"] + q, 2)
    for rack, status, at in db.execute(select(StockCount.rack, StockCount.status, StockCount.count_date)
                                       .where(StockCount.shop_id == shop_id, StockCount.rack != "")
                                       .order_by(StockCount.id)):
        if rack in out:
            if status == "open":
                out[rack]["open"] = True
            elif at and (out[rack]["last"] is None or at > out[rack]["last"]):
                out[rack]["last"] = at
    return sorted(out.values(), key=lambda r: (r["rack"] == NO_RACK, _sort_key(r["rack"])))


def _listed(p: Product, qty: float) -> bool:
    return p.kind != "service" and (p.active or bool(qty))


def line(p: Product, shop: Shop, qty: float, away: float = 0.0, kept: float = 0.0, rack: str = "") -> dict:
    """One product as one line of the sheet."""
    return {"product_id": p.id, "barcode": code_for(shop, p), "sku": p.sku, "name": p.name,
            "brand": p.brand.name if p.brand else "", "category": p.category.name if p.category else "",
            "model": p.model or "", "colour": p.colour or "", "size": p.size or "", "price": float(p.price or 0),
            "unit_cost": float(p.cost or 0), "system_qty": qty, "away": away, "held": kept, "rack": rack,
            "codes": [c for c in {p.sku, p.item_no, p.barcode, code_for(shop, p)} if c],
            "counted_qty": None, "variance": 0.0, "recheck": False}


def lines(db: Session, shop: Shop, rack: str) -> list[dict]:
    """What should be in the rack, with the quantities of a count in progress."""
    racks = racks_of(db, shop.id)
    shelf, away = shelf_stock(db, shop.id)
    kept = held(db, shop.id)
    if rack == NO_RACK:
        ids = [pid for pid, q in shelf.items() if q and pid not in racks]
    else:
        ids = [pid for pid, r in racks.items() if r == rack]
    out = [line(p, shop, shelf.get(p.id, 0.0), away.get(p.id, 0.0), kept.get(p.id, 0.0), racks.get(p.id, ""))
           for p in _products(db, ids) if _listed(p, shelf.get(p.id, 0.0))]
    sc = open_count(db, shop.id, rack)
    if sc:
        saved = {x["product_id"]: x for x in json.loads(sc.lines_json or "[]")}
        for x in out:
            old = saved.get(x["product_id"])
            if old and old.get("counted_qty") is not None:
                x["counted_qty"] = old["counted_qty"]
                # sold or received since it was counted: the number has to be looked at again
                x["recheck"] = bool(old.get("recheck")) or abs(x["system_qty"] - old["system_qty"]) > 1e-9
    return sorted(out, key=lambda x: (x["brand"].lower(), x["model"].lower(), x["name"].lower(), x["sku"]))


def _products(db: Session, ids) -> list[Product]:
    ids, out = list(ids), []
    for i in range(0, len(ids), 500):
        out += db.execute(select(Product).where(Product.id.in_(ids[i:i + 500]))).scalars().unique()
    return out


def _quantity(raw) -> float | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        q = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{raw} is not a quantity")
    if not math.isfinite(q) or q < 0 or q > MAX_QTY:
        raise ValueError("a counted quantity must be 0 or more")
    return round(q, 2)


def count_day(raw) -> datetime:
    """The day a rack was counted, from the form: today when left out, never later."""
    from ..web import parse_date
    today = datetime.combine(datetime.now().date(), datetime.min.time())
    try:
        day = parse_date(raw, today)
    except ValueError:
        raise ValueError("The count date is not a date.")
    if day > today:
        raise ValueError("The count date cannot be in the future.")
    return day


def save(db: Session, shop: Shop, rack: str, counted: dict[int, dict], *, finish: bool,
         user_id: int | None = None, day: datetime | None = None) -> tuple[StockCount, int]:
    """Keep a rack's counted quantities; finish also moves the differences into
    the books. counted: {product id: {"qty": counted or None, "shown": the
    current stock on the screen}}. Products left blank are not touched. day: when
    it was counted; the stock itself is corrected as of now.

    Returns the count and how many lines must be looked at again because stock
    moved while they were counted: then nothing is posted."""
    sheet = lines(db, shop, rack)
    recheck = 0
    for x in sheet:
        got = counted.get(x["product_id"]) or {}
        x["counted_qty"] = q = _quantity(got.get("qty"))
        x["variance"] = round(q - x["system_qty"], 2) if q is not None else 0.0
        shown = got.get("shown")
        x["recheck"] = q is not None and (shown is None or abs(float(shown) - x["system_qty"]) > 1e-9)
        recheck += x["recheck"]
    done = [x for x in sheet if x["counted_qty"] is not None]
    if not done:
        raise ValueError("Enter the physical stock of at least one product first.")
    sc = open_count(db, shop.id, rack)
    if sc is None:
        sc = StockCount(number=next_number(db, StockCount, "CNT"), shop_id=shop.id, rack=rack, created_by=user_id)
        db.add(sc)
    sc.count_date = day or count_day(None)
    sc.lines_json = json.dumps(sheet)
    sc.variance_value = round(sum(x["variance"] * x["unit_cost"] for x in done), 2)
    db.flush()
    if finish and not recheck:
        sc.posted_at, sc.posted_by = datetime.utcnow(), user_id
        phase7.post_stock_count(db, sc, user_id=user_id or 0)
    return sc, recheck


def totals(sheet: list[dict]) -> dict:
    done = [x for x in sheet if x.get("counted_qty") is not None]
    return {"lines": len(sheet), "counted": len(done), "system": round(sum(x["system_qty"] for x in sheet), 2),
            "physical": round(sum(x["counted_qty"] for x in done), 2),
            "match": sum(1 for x in done if not x["variance"]),
            "short": round(-sum(x["variance"] for x in done if x["variance"] < 0), 2),
            "extra": round(sum(x["variance"] for x in done if x["variance"] > 0), 2),
            "short_lines": sum(1 for x in done if x["variance"] < 0),
            "extra_lines": sum(1 for x in done if x["variance"] > 0)}


def incoming(db, shop, po, rack):
    """Count the same SKU across any number of incoming racks for a single PO."""
    from ..models import PurchaseRackCount
    from .purchase_entry import quantities
    expected = quantities(db, po)
    here, others, saved = {}, {}, {}
    for entry in db.scalars(select(PurchaseRackCount).where(PurchaseRackCount.po_id == po.id)):
        saved[entry.rack] = sum(entry.quantities.values())
        for pid, qty in entry.quantities.items():
            target = here if entry.rack == rack else others
            target[int(pid)] = target.get(int(pid), 0) + qty
    sheet = []
    for p in _products(db, set(expected) | set(others) | set(here)):
        x = line(p, shop, expected.get(p.id, 0))
        x.update(counted_qty=here.get(p.id), other=others.get(p.id, 0))
        sheet.append(x)
    return sheet, saved


def incoming_day(db, po, rack):
    from ..models import PurchaseRackCount
    entry = db.scalar(select(PurchaseRackCount).where(PurchaseRackCount.po_id == po.id, PurchaseRackCount.rack == rack))
    return (entry.count_date or entry.updated_at) if entry else None


def save_incoming(db, po, rack, counted, user_id, day=None):
    from ..models import PurchaseRackCount
    values = {str(pid): _quantity(x["qty"]) for pid, x in counted.items() if x["qty"] is not None}
    if not values or any(q is None or not q.is_integer() for q in values.values()):
        raise ValueError("Enter a whole number of units in this rack.")
    products = _products(db, [int(k) for k in values])
    if len(products) != len(values) or any(p.kind == "service" for p in products):
        raise ValueError("Check the products in this rack.")
    entry = db.scalar(select(PurchaseRackCount).where(PurchaseRackCount.po_id == po.id,
                                                     PurchaseRackCount.rack == rack))
    if not entry:
        entry = PurchaseRackCount(po_id=po.id, rack=rack)
        db.add(entry)
    entry.quantities, entry.updated_by, entry.updated_at = values, user_id, datetime.utcnow()
    entry.count_date = day or count_day(None)
