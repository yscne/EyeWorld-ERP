"""Shop-numbered barcodes: 8 digits, the first 2 name the shop.

Every shop has a 2-digit number (SH01 -> 01, head office -> 00) and every
product a 6-digit item number below 500000. A shop's barcode for a product
is the two together: shop 01, item 100578 -> 01100578. Nothing is stored per
shop, so a label printed in any shop finds the product everywhere.

From 500000 up, the 6 digits are custom lenses: each lens bought on a
purchase order for a customer's order gets its own code, the customer's shop
number + that shop's next lens number (02500017), kept in lens_codes.
Only the main computer gives these numbers (and item and shop numbers).

Product.barcode is the maker's code on the box (EAN-13...): a second code
that scans, never printed by us.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import Integer, cast, event, func, select
from sqlalchemy.orm import Session

from .. import config
from ..models import (LensCode, POLine, Product, SalesOrder, SalesOrderLine, Shop,
                      SyncState)
from .sync_capture import capture, txn

ITEM_LIMIT = 500000          # item numbers 000001..499999
LENS_FIRST = 500000          # custom lenses 500000..999999, per shop
LENS_LAST = 999999
HEAD_OFFICE_NO = "00"
BACKFILL_KEY = "shop_barcodes"

_SHOP_CODE = re.compile(r"^SH(\d{1,2})$")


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
def next_item_no(session: Session, taken: set[str] | None = None) -> str:
    """One past the highest item number in use."""
    with session.no_autoflush:
        top = session.execute(select(func.max(cast(Product.item_no, Integer)))
                              .where(Product.item_no != "")).scalar() or 0
    pending = [int(x) for x in (taken or set()) if x]
    pending += [int(o.item_no) for o in session.new if isinstance(o, Product) and o.item_no]
    n = max([top, *pending]) + 1
    if n >= ITEM_LIMIT:
        raise ValueError("Item numbers for barcodes are used up (499999).")
    return f"{n:06d}"


def number_missing(session: Session) -> list[Product]:
    """Products still without an item number get the next ones."""
    out = []
    with txn() as t:
        for p in session.execute(select(Product).where(Product.item_no == "").order_by(Product.id)).scalars():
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
    """The barcode a label in this shop carries for the product."""
    item = getattr(product, "item_no", "") or ""
    if shop is not None and shop.barcode_no and item:
        return shop.barcode_no + item
    return item or (getattr(product, "barcode", "") or "") or (getattr(product, "sku", "") or "")


# ---------------------------------------------------------------- scanning
@dataclass
class Hit:
    product: Product | None = None
    shop: Shop | None = None        # the shop the code was printed for
    lens: LensCode | None = None


def resolve(session: Session, raw: str) -> Hit | None:
    """What a scanned or typed code names: a shop's 8-digit code (any shop's),
    a custom lens code, an old 6-digit code, the SKU or the maker's barcode."""
    c = (raw or "").strip()
    if not c:
        return None
    if len(c) == 8 and c.isdigit():
        shop = session.execute(select(Shop).where(Shop.barcode_no == c[:2])).scalars().first()
        if shop is not None:
            if int(c[2:]) < ITEM_LIMIT:
                p = session.execute(select(Product).where(Product.item_no == c[2:])).scalars().first()
                if p is not None:
                    return Hit(product=p, shop=shop)
            else:
                lens = session.execute(select(LensCode).where(LensCode.code == c)).scalars().first()
                if lens is not None:
                    return Hit(product=session.get(Product, lens.product_id), shop=shop, lens=lens)
    if len(c) == 6 and c.isdigit():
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
    """Why a maker's barcode cannot go on this product ("" when it can)."""
    if not code:
        return ""
    hit = resolve(session, code)
    if hit is not None and hit.lens is not None:
        return f"{code} is the barcode of a custom lens."
    if hit is not None and hit.product is not None and hit.product.id != product_id:
        return f"Barcode {code} already finds {hit.product.name}."
    return ""


# ----------------------------------------------------------- custom lenses
def _next_lens_seq(session: Session, shop_id: int) -> int:
    with session.no_autoflush:
        top = session.execute(select(func.max(LensCode.seq)).where(LensCode.shop_id == shop_id)).scalar()
    n = max(int(top or 0) + 1, LENS_FIRST)
    if n > LENS_LAST:
        raise ValueError("Custom lens barcodes for this shop are used up.")
    return n


def is_custom_lens(session: Session, pl: POLine) -> bool:
    """A lens bought for a customer's order line."""
    if not pl.source_so_line_id:
        return False
    p = session.get(Product, pl.product_id)
    return bool(p and p.kind == "lens")


def lens_codes_for_po_line(session: Session, pl: POLine, t=None) -> list[LensCode]:
    """Give a custom lens PO line one code per lens. A line for a request line
    that already has codes (bought again on another PO) takes those over; new
    lenses for an order line that had codes (a remake) replace the old ones."""
    if config.is_shop() or not is_custom_lens(session, pl):
        # only the main computer numbers lenses, so a shop computer working
        # offline cannot take a number head office gives to a remake
        return []
    so_line = session.get(SalesOrderLine, pl.source_so_line_id)
    order = session.get(SalesOrder, so_line.order_id) if so_line else None
    shop = session.get(Shop, order.shop_id) if order else None
    if shop is None:
        return []
    if not shop.barcode_no:
        shop.barcode_no = next_shop_no(session, shop)
        capture(session, shop, "update", t)
    want = max(1, int(round(pl.qty or 0)))
    mine: list[LensCode] = []
    if pl.request_line_id:
        mine = list(session.execute(select(LensCode).where(
            LensCode.request_line_id == pl.request_line_id, LensCode.status == "active")
            .order_by(LensCode.unit)).scalars())
    for lc in mine:
        if lc.po_line_id != pl.id:
            lc.po_line_id = pl.id
            capture(session, lc, "update", t)
    before = []
    if not mine:
        before = list(session.execute(select(LensCode).where(
            LensCode.so_line_id == so_line.id, LensCode.status == "active")
            .order_by(LensCode.unit)).scalars())
    made = []
    for unit in range(len(mine) + 1, want + 1):
        seq = _next_lens_seq(session, shop.id)
        lc = LensCode(code=f"{shop.barcode_no}{seq:06d}", shop_id=shop.id, seq=seq, order_id=order.id,
                      so_line_id=so_line.id, request_line_id=pl.request_line_id, po_line_id=pl.id,
                      product_id=pl.product_id, unit=unit)
        session.add(lc)
        session.flush()
        capture(session, lc, "insert", t)
        made.append(lc)
    for i, old in enumerate(before):
        old.status = "replaced"
        old.replaced_by_id = made[min(i, len(made) - 1)].id if made else None
        capture(session, old, "update", t)
    return mine + made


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
    number, however it is made (form, import, seed, tests)."""
    shops = [o for o in session.new if isinstance(o, Shop) and not o.barcode_no]
    if shops:
        taken = _taken_shop_nos(session)
        for s in sorted(shops, key=lambda s: not s.is_head_office):
            s.barcode_no = next_shop_no(session, s, taken)
            taken.add(s.barcode_no)
    # One-off products created at a branch receive their number from HQ on sync.
    from . import node
    if node.is_shop():
        return
    products = [o for o in session.new if isinstance(o, Product) and not o.item_no]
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
    """Once: number the shops and products made before barcodes had shop
    numbers. A 6-digit code from the old software becomes the item number,
    so labels already on the goods keep scanning."""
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
            if p.item_no:
                continue
            old = next((c for c in ((p.barcode or "").strip(), (p.sku or "").strip())
                        if len(c) == 6 and c.isdigit() and 0 < int(c) < ITEM_LIMIT and c not in used), "")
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
