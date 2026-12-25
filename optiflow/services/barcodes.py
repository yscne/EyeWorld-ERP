"""Barcodes: 7 digits.

Stock: every product has a 7-digit item number from 1000000 up, and that is
its barcode in every shop. A purchase order brings in its own numbers: the
same frame bought again on another PO is a new product with the next number
(purchase_entry.assign_lots), so two pieces share a code only when they came
on the same PO. Stock loaded from the shops' old software keeps their codes
(Malappuram's 7 digits as they were, Perinthalmanna's 6 digits with 11 in
place of the first 1); the old code stays on Product.barcode, so old tags
still scan.

Custom lenses: each lens a customer's order line needs bought gets its own
code when the order is saved: the customer's shop number (2 digits: 01, 02;
head office 00) + that shop's next lens number (5 digits): 0200017. It starts
with 0, so it is never a stock code. A shop's orders are saved on one
computer (its own, or the main computer when it has none), and that computer
counts the shop's lens numbers from 00001. When the main computer has to number
a lens for a shop with its own computer (an order from an older version, a
discount approved at head office) it takes them from 90000 up, so the two
never hand out the same code.

Product.barcode is a second code that scans and is never printed by us: the
maker's code on the box (EAN-13...) or the shop's old code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import Integer, cast, event, func, select
from sqlalchemy.orm import Session

from ..models import (LensCode, POLine, Product, SalesOrder, SalesOrderLine, Shop,
                      StockRequestLine, SyncState)
from .sync_capture import capture, txn

ITEM_DIGITS = 7
ITEM_FIRST = 1000000         # item numbers 1000000..9999999
ITEM_LAST = 9999999
LENS_FIRST = 1               # custom lenses: shop number + 00001..99999
LENS_LAST = 99999
LENS_MAIN_FIRST = 90000      # numbered on the main computer for a shop that has its own
HEAD_OFFICE_NO = "00"
BACKFILL_KEY = "shop_barcodes"

_SHOP_CODE = re.compile(r"^SH(\d{1,2})$")
_ITEM = re.compile(r"^[1-9]\d{6}$")
_LENS = re.compile(r"^0\d{6}$")


# ------------------------------------------------------------ shop numbers
def _taken_shop_nos(session: Session) -> set[str]:
    with session.no_autoflush:
        taken = set(session.execute(select(Shop.barcode_no).where(Shop.barcode_no != "")).scalars())
    taken |= {o.barcode_no for o in session.new if isinstance(o, Shop) and o.barcode_no}
    return taken


def next_shop_no(session: Session, shop: Shop, taken: set[str] | None = None) -> str:
    """The number a shop gets: head office 00, SH07 07, else the first free."""
    taken = _taken_shop_nos(session) if taken is None else taken
    if shop.is_head_office and HEAD_OFFICE_NO not in taken:
        return HEAD_OFFICE_NO
    m = _SHOP_CODE.match(shop.code or "")
    if m and 1 <= int(m.group(1)) <= 99 and f"{int(m.group(1)):02d}" not in taken:
        return f"{int(m.group(1)):02d}"
    for n in range(1, 100):
        if f"{n:02d}" not in taken:
            return f"{n:02d}"
    raise ValueError("All 99 shop numbers for barcodes are used.")


# ------------------------------------------------------------ item numbers
def is_item_code(code: str) -> bool:
    return bool(_ITEM.match(code or ""))


def next_item_no(session: Session, taken: set[str] | None = None) -> str:
    """One past the highest 7-digit item number in use (1000000 at the least)."""
    with session.no_autoflush:
        top = session.execute(select(func.max(cast(Product.item_no, Integer)))
                              .where(func.length(Product.item_no) == ITEM_DIGITS,
                                     Product.item_no.op("GLOB")("[1-9]*"))).scalar() or 0
    pending = [int(x) for x in (taken or set()) if is_item_code(x)]
    pending += [int(o.item_no) for o in session.new if isinstance(o, Product) and is_item_code(o.item_no)]
    n = max([top, ITEM_FIRST - 1, *pending]) + 1
    if n > ITEM_LAST:
        raise ValueError("Item numbers for barcodes are used up (9999999).")
    return str(n)


def is_one_off(p) -> bool:
    """A special order's own product: never in the catalogue, never numbered."""
    return bool(p is not None and (p.sku or "").startswith("SO-"))


def number_missing(session: Session) -> list[Product]:
    """Products still without an item number get the next ones."""
    out = []
    with txn() as t:
        for p in session.execute(select(Product).where(Product.item_no == "").order_by(Product.id)).scalars():
            if is_one_off(p):
                continue
            p.item_no = next_item_no(session, {x.item_no for x in out})
            capture(session, p, "update", t)
            out.append(p)
        session.flush()
    return out


def ean13_check_digit(twelve: str) -> int:
    """For makers' EAN-13 codes (the demo catalog makes some)."""
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(twelve))
    return (10 - total % 10) % 10


def code_for(shop: Shop | None, product) -> str:
    """The barcode on the product's label: its item number, in every shop."""
    item = getattr(product, "item_no", "") or ""
    return item or (getattr(product, "barcode", "") or "") or (getattr(product, "sku", "") or "")


# ---------------------------------------------------------------- scanning
@dataclass
class Hit:
    product: Product | None = None
    shop: Shop | None = None        # a lens code: the customer's shop
    lens: LensCode | None = None


def resolve(session: Session, raw: str) -> Hit | None:
    """What a scanned or typed code names: a 7-digit item number, a custom
    lens code (7 digits from 0), the SKU, or the second code (the maker's
    barcode or the shop's old code)."""
    c = (raw or "").strip()
    if not c:
        return None
    if _LENS.match(c):
        lens = session.execute(select(LensCode).where(LensCode.code == c)).scalars().first()
        if lens is not None:
            shop = session.execute(select(Shop).where(Shop.barcode_no == c[:2])).scalars().first()
            return Hit(product=session.get(Product, lens.product_id), shop=shop, lens=lens)
    if _ITEM.match(c):
        p = session.execute(select(Product).where(Product.item_no == c)).scalars().first()
        if p is not None:
            return Hit(product=p)
    p = (session.execute(select(Product).where(func.lower(Product.sku) == c.lower())).scalars().first()
         or session.execute(select(Product).where(Product.barcode == c)).scalars().first())
    if p is None and c.isdigit() and len(c) >= 8:
        # UPC-A and EAN-13 differ by a leading 0
        p = session.execute(select(Product).where(
            Product.barcode != "", func.ltrim(Product.barcode, "0") == c.lstrip("0"))).scalars().first()
    return Hit(product=p) if p is not None else None


def maker_code_problem(session: Session, code: str, product_id: int = 0) -> str:
    """Why a second barcode cannot go on this product ("" when it can)."""
    if not code:
        return ""
    if _LENS.match(code):
        return f"{code} has the form of a custom lens barcode."
    hit = resolve(session, code)
    if hit is not None and hit.lens is not None:
        return f"{code} is the barcode of a custom lens."
    if hit is not None and hit.product is not None and hit.product.id != product_id:
        return f"Barcode {code} already finds {hit.product.name}."
    return ""


# ----------------------------------------------------------- custom lenses
def lens_range(shop: Shop | None) -> tuple[int, int] | None:
    """The lens numbers this computer may give the shop's lenses, or None."""
    from . import node
    if shop is None or not shop.barcode_no:
        return None
    if node.is_shop():
        return (LENS_FIRST, LENS_MAIN_FIRST - 1) if node.node_number() == shop.id else None
    return (LENS_MAIN_FIRST, LENS_LAST) if shop.own_computer else (LENS_FIRST, LENS_MAIN_FIRST - 1)


def _next_lens_seq(session: Session, shop_id: int, lo: int, hi: int) -> int:
    with session.no_autoflush:
        top = session.execute(select(func.max(LensCode.seq)).where(
            LensCode.shop_id == shop_id, LensCode.seq >= lo, LensCode.seq <= hi)).scalar()
    pending = [o.seq for o in session.new if isinstance(o, LensCode) and o.shop_id == shop_id
               and lo <= o.seq <= hi]
    n = max([int(top or 0), lo - 1, *pending]) + 1
    if n > hi:
        raise ValueError("Custom lens barcodes for this shop are used up.")
    return n


def needs_lens_code(product: Product | None) -> bool:
    """A lens bought for a customer, and a contact lens made to order."""
    if product is None:
        return False
    return product.kind == "lens" or (product.kind == "contact_lens" and is_one_off(product))


def is_custom_lens(session: Session, pl: POLine) -> bool:
    """A lens bought for a customer's order line."""
    if not pl.source_so_line_id:
        return False
    return needs_lens_code(session.get(Product, pl.product_id))


def _show_on_line(session: Session, so_line: SalesOrderLine, t) -> None:
    codes = [c.code for c in session.execute(select(LensCode).where(
        LensCode.so_line_id == so_line.id, LensCode.status == "active").order_by(LensCode.unit)).scalars()]
    text = ", ".join(codes)[:40]
    if codes and so_line.barcode != text:
        so_line.barcode = text
        capture(session, so_line, "update", t)


def _make(session: Session, shop: Shop, order: SalesOrder, so_line: SalesOrderLine, rl_id, unit: int, t) -> LensCode:
    seq = _next_lens_seq(session, shop.id, *lens_range(shop))
    lc = LensCode(code=f"{shop.barcode_no}{seq:05d}", shop_id=shop.id, seq=seq, order_id=order.id,
                  so_line_id=so_line.id, request_line_id=rl_id, product_id=so_line.product_id, unit=unit)
    session.add(lc)
    session.flush()
    capture(session, lc, "insert", t)
    return lc


def lens_codes_for_request_line(session: Session, rl: StockRequestLine, t=None) -> list[LensCode]:
    """Give the lenses a request asks for on a customer's order line their
    codes: when the order is saved. Codes left behind by the same order's
    edited lines are taken over first; a line that already had codes from an
    earlier request (a remake) gets new ones, and the old ones are marked
    replaced."""
    if not rl.so_line_id:
        return []
    so_line = session.get(SalesOrderLine, rl.so_line_id)
    order = session.get(SalesOrder, so_line.order_id) if so_line else None
    shop = session.get(Shop, order.shop_id) if order else None
    if so_line is None or not needs_lens_code(session.get(Product, so_line.product_id)) or not lens_range(shop):
        return []
    want = max(1, int(round(rl.qty or 0)))
    mine = list(session.execute(select(LensCode).where(
        LensCode.request_line_id == rl.id, LensCode.status == "active").order_by(LensCode.unit)).scalars())
    if len(mine) >= want:
        return mine
    for lc in session.execute(select(LensCode).where(
            LensCode.order_id == order.id, LensCode.status == "active",
            LensCode.product_id == so_line.product_id, _loose(order.id))
            .order_by(LensCode.unit, LensCode.id)).scalars():
        if len(mine) >= want:
            break
        lc.so_line_id, lc.request_line_id, lc.unit = so_line.id, rl.id, len(mine) + 1
        capture(session, lc, "update", t)
        mine.append(lc)
    before = []
    if not mine:
        before = list(session.execute(select(LensCode).where(
            LensCode.so_line_id == so_line.id, LensCode.status == "active").order_by(LensCode.unit)).scalars())
    made = [_make(session, shop, order, so_line, rl.id, unit, t) for unit in range(len(mine) + 1, want + 1)]
    for i, old in enumerate(before):
        old.status = "replaced"
        old.replaced_by_id = made[min(i, len(made) - 1)].id if made else None
        capture(session, old, "update", t)
    session.flush()
    _show_on_line(session, so_line, t)
    return mine + made


def _loose(order_id: int):
    """Codes whose order line an edit took away (update_sales_order clears it)."""
    live_lines = select(SalesOrderLine.id).where(SalesOrderLine.order_id == order_id)
    return LensCode.so_line_id.is_(None) | LensCode.so_line_id.not_in(live_lines)


def cancel_orphans(session: Session, order_id: int, t=None) -> int:
    """Codes of lines an edit took off the order stop counting."""
    n = 0
    for lc in session.execute(select(LensCode).where(
            LensCode.order_id == order_id, LensCode.status == "active", _loose(order_id))).scalars():
        lc.status = "cancelled"
        capture(session, lc, "update", t)
        n += 1
    return n


def lens_codes_for_po_line(session: Session, pl: POLine, t=None) -> list[LensCode]:
    """The codes of the lenses a PO line buys: those made with the order (by
    its request line, else its order line). Only a line that has none yet, of
    a shop this computer numbers for, is numbered here."""
    if not is_custom_lens(session, pl):
        return []
    q = select(LensCode).where(LensCode.status == "active").order_by(LensCode.unit)
    codes = list(session.execute(q.where(LensCode.request_line_id == pl.request_line_id)).scalars()) \
        if pl.request_line_id else []
    if not codes:
        codes = list(session.execute(q.where(LensCode.so_line_id == pl.source_so_line_id)).scalars())
    if not codes and pl.request_line_id:
        rl = session.get(StockRequestLine, pl.request_line_id)
        codes = lens_codes_for_request_line(session, rl, t) if rl else []
    for lc in codes:
        if lc.po_line_id != pl.id:
            lc.po_line_id = pl.id
            capture(session, lc, "update", t)
    if codes:
        import json
        try:
            details = json.loads(pl.details or "{}") or {}
        except ValueError:
            details = {}
        text = ", ".join(c.code for c in codes)
        if details.get("barcode") != text:
            details["barcode"] = text
            pl.details = json.dumps(details)
    return codes


def cancel_lens_codes(session: Session, *, request_line_ids=(), po_line_ids=(), t=None) -> int:
    """Lenses that will not be bought after all: their codes stop counting."""
    conds = []
    if request_line_ids:
        conds.append(LensCode.request_line_id.in_(list(request_line_ids)))
    if po_line_ids:
        conds.append(LensCode.po_line_id.in_(list(po_line_ids)))
    n = 0
    for cond in conds:
        for lc in session.execute(select(LensCode).where(cond, LensCode.status == "active")).scalars():
            lc.status = "cancelled"
            capture(session, lc, "update", t)
            n += 1
    return n


def lens_codes_of(session: Session, *, po_id: int | None = None, order_id: int | None = None) -> dict:
    """Codes by PO line id (po_id given) or by sales order line id (order_id)."""
    out: dict[int, list[LensCode]] = {}
    if po_id is not None:
        line_ids = list(session.execute(select(POLine.id).where(POLine.po_id == po_id)).scalars())
        for lc in session.execute(select(LensCode).where(LensCode.po_line_id.in_(line_ids or [0]))
                                  .order_by(LensCode.id)).scalars():
            out.setdefault(lc.po_line_id, []).append(lc)
    elif order_id is not None:
        for lc in session.execute(select(LensCode).where(LensCode.order_id == order_id)
                                  .order_by(LensCode.id)).scalars():
            out.setdefault(lc.so_line_id, []).append(lc)
    return out


# ------------------------------------------------- numbers for new rows
def _number_new_rows(session: Session, flush_context, instances) -> None:
    """Every new shop gets its shop number and every new product its item
    number, however it is made (form, import, seed, tests). A special order's
    own product is never numbered: its order (and a lens its lens code) names it."""
    shops = [o for o in session.new if isinstance(o, Shop) and not o.barcode_no]
    if shops:
        taken = _taken_shop_nos(session)
        for s in sorted(shops, key=lambda s: not s.is_head_office):
            s.barcode_no = next_shop_no(session, s, taken)
            taken.add(s.barcode_no)
    # only the main computer gives item numbers
    from . import node
    if node.is_shop():
        return
    products = [o for o in session.new if isinstance(o, Product) and not o.item_no and not is_one_off(o)]
    taken_items: set[str] = set()
    for p in products:
        p.item_no = next_item_no(session, taken_items)
        taken_items.add(p.item_no)


_installed = False


def install() -> None:
    """Number new shops and products on this node (head office only: shops
    get their catalog from head office)."""
    global _installed
    if not _installed:
        event.listen(Session, "before_flush", _number_new_rows)
        _installed = True


def backfill(session: Session) -> bool:
    """Once: number the shops and products made before every product had an
    item number. A 7-digit code from the old software becomes the item
    number, so labels already on the goods keep scanning."""
    if session.get(SyncState, BACKFILL_KEY) is not None:
        return False
    with txn() as t:
        shops = list(session.execute(select(Shop).order_by(Shop.is_head_office.desc(), Shop.id)).scalars())
        taken = {s.barcode_no for s in shops if s.barcode_no}
        for s in shops:
            if not s.barcode_no:
                s.barcode_no = next_shop_no(session, s, taken)
                taken.add(s.barcode_no)
                capture(session, s, "update", t)
        products = list(session.execute(select(Product).order_by(Product.id)).scalars())
        used = {p.item_no for p in products if p.item_no}
        later = []
        for p in products:
            if p.item_no or is_one_off(p):
                continue
            old = next((c for c in ((p.barcode or "").strip(), (p.sku or "").strip())
                        if is_item_code(c) and c not in used), "")
            if not old:
                later.append(p)
                continue
            p.item_no = old
            used.add(old)
            if p.barcode == old:
                p.barcode = ""      # it is the item number now; the SKU keeps the old code too
            capture(session, p, "update", t)
        for p in later:
            p.item_no = next_item_no(session, used)
            used.add(p.item_no)
            capture(session, p, "update", t)
        session.add(SyncState(key=BACKFILL_KEY, value="1"))
        session.flush()
    return True
