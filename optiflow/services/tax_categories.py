"""Tax and HSN by item category (frame, sunglass, lens…), set by the admin.

A product takes its GST rate and its HSN/SAC code from its category. A code
typed on the product itself wins over the category's.
"""
from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Category, Product, SyncState, TaxRate, TaxSettings
from .sync_capture import capture, txn

KINDS = {"frame": "Frame / eyewear", "lens": "Spectacle lens", "contact_lens": "Contact lens",
         "solution": "Solution", "accessory": "Accessory", "service": "Service"}

# What an optical shop usually sells. GST rates as in force from 22-09-2025:
# name, product kind, HSN/SAC, tax code, asks for eye power, position, what 6 digits look like
DEFAULTS = [
    ("Frames", "frame", "9003", "GST5", False, 10, "900311 plastic, 900319 metal and other"),
    ("Sunglasses", "frame", "9004", "GST18", False, 20, "900410 sunglasses (5% if made to correct vision)"),
    ("Lenses", "lens", "9001", "GST5", True, 30, "900150 plastic, 900140 glass"),
    ("Contact Lenses", "contact_lens", "9001", "GST5", True, 40, "900130"),
    ("Reading Glasses", "frame", "9004", "GST5", True, 50, "900490 ready-made glasses that correct vision"),
    ("Safety & Swim Goggles", "frame", "9004", "GST18", False, 60, "900490 (5% if made to correct vision)"),
    ("Solutions", "solution", "3307", "GST18", False, 70, "330790 lens care solution; confirm with your accountant"),
    ("Accessories", "accessory", "4202", "GST18", False, 80, "420232 cases; cloths and cords have other codes"),
    ("Services", "service", "9987", "GST18", False, 90, "998729 repair and fitting; confirm with your accountant"),
    ("Eye Tests", "service", "9993", "EX", False, 100, "999312 medical services; confirm the exemption with your accountant"),
]
HINTS = {d[0]: d[6] for d in DEFAULTS}
SEEDED = "tax_categories_seeded"


def rates(session: Session) -> list[TaxRate]:
    """Rates a category can use: added on top of the price, for sales."""
    return list(session.execute(select(TaxRate).where(
        TaxRate.active == True, TaxRate.inclusive == False,  # noqa: E712
        TaxRate.kind != "input").order_by(TaxRate.rate, TaxRate.code)).scalars())


def seed_defaults(session: Session) -> int:
    """Once: fill the usual optical categories with their HSN and GST rate.
    Product tax rates are left alone until the admin applies them."""
    if session.get(SyncState, SEEDED) is not None:
        return 0
    by_code = {r.code: r.id for r in session.execute(select(TaxRate)).scalars()}
    have = {c.name.strip().lower(): c for c in session.execute(select(Category)).scalars()}
    with txn() as t:
        for name, kind, hsn, code, power, sort, _ in DEFAULTS:
            cat = have.get(name.lower())
            op = "update"
            if cat is None:
                cat, op = Category(name=name, kind="", hsn_code="", active=True), "insert"
                session.add(cat)
            if cat.kind or cat.hsn_code:
                continue
            cat.kind, cat.hsn_code, cat.tax_rate_id = kind, hsn, by_code.get(code)
            cat.has_power, cat.sort = power, sort
            session.flush()
            capture(session, cat, op, t)
        session.add(SyncState(key=SEEDED, value="1"))
        session.flush()
    return len(DEFAULTS)


READERS_POWER = "reading_glasses_power"


def reading_glasses_power(session: Session) -> bool:
    """Once: reading glasses are made to a power, so their lines ask for it."""
    if session.get(SyncState, READERS_POWER) is not None:
        return False
    with txn() as t:
        for cat in session.execute(select(Category).where(
                func.lower(Category.name) == "reading glasses")).scalars():
            if not cat.has_power:
                cat.has_power = True
                capture(session, cat, "update", t)
        session.add(SyncState(key=READERS_POWER, value="1"))
        session.flush()
    return True


class Lookup:
    """Category, HSN and lens-power answers for many products in one go."""

    def __init__(self, session: Session):
        self.cats = list(session.execute(select(Category).order_by(Category.sort, Category.name)).scalars())
        self.by_id = {c.id: c for c in self.cats}
        self.rate = {r.id: r for r in session.execute(select(TaxRate)).scalars()}

    @property
    def active(self) -> list[Category]:
        return [c for c in self.cats if c.active]

    def category(self, p: Product | None) -> Category | None:
        """The product's category; a product without one is placed by its name and kind."""
        if p is None:
            return None
        if p.category_id in self.by_id:
            return self.by_id[p.category_id]
        usable = [c for c in self.active if c.kind == p.kind]
        if p.kind == "frame":
            text = f"{p.name} {p.sku}".lower().replace(" ", "")
            want = "sunglass" if "sunglass" in text or "goggle" in text else "frame"
            usable = [c for c in usable if want in c.name.lower().replace(" ", "")] or usable
        return usable[0] if usable else None

    def hsn(self, p: Product | None) -> str:
        if p is None:
            return ""
        cat = self.category(p)
        return (p.hsn_code or (cat.hsn_code if cat else "") or "").strip()[:12]

    def has_power(self, p: Product | None) -> bool:
        if p is None:
            return False
        cat = self.category(p)
        return bool(cat.has_power) if cat and cat.kind else p.kind in ("lens", "contact_lens")

    def tax(self, cat: Category | None) -> float | None:
        rate = self.rate.get(cat.tax_rate_id) if cat and cat.tax_rate_id else None
        return rate.rate if rate else None


def hsn_digits(session: Session) -> int:
    ts = session.execute(select(TaxSettings).limit(1)).scalar_one_or_none()
    return 6 if ts and (ts.hsn_digits or 4) >= 6 else 4


def check_hsn(raw: str) -> str:
    code = re.sub(r"\s", "", str(raw or ""))
    if code and not re.fullmatch(r"\d{4}|\d{6}|\d{8}", code):
        raise ValueError(f"“{code}” is not an HSN/SAC code: use 4, 6 or 8 digits")
    return code


def set_category(session: Session, product: Product, cat: Category, lookup: Lookup, t) -> None:
    """Put a product in a category, with the category's GST rate."""
    product.category_id = cat.id
    if cat.kind:
        product.kind = cat.kind
    rate = lookup.tax(cat)
    if rate is not None:
        product.tax_rate, product.tax_rate_id = rate, cat.tax_rate_id
    capture(session, product, "update", t)


def apply_rate(session: Session, cat: Category, lookup: Lookup, t, was: float | None = None,
               every: bool = False) -> int:
    """Give the category's products its GST rate: those taxed at its old rate
    (was), or every one of them."""
    rate = lookup.tax(cat)
    if rate is None:
        return 0
    n = 0
    for p in session.execute(select(Product).where(Product.category_id == cat.id)).scalars():
        if not every and (was is None or abs((p.tax_rate or 0) - was) > 1e-9):
            continue     # taxed at its own rate on purpose
        if abs((p.tax_rate or 0) - rate) > 1e-9 or p.tax_rate_id != cat.tax_rate_id:
            p.tax_rate, p.tax_rate_id = rate, cat.tax_rate_id
            capture(session, p, "update", t)
            n += 1
    return n


def off_rate(session: Session, lookup: Lookup) -> dict[int, int]:
    """Per category, how many products are taxed at another rate."""
    out: dict[int, int] = {}
    for cid, rate, n in session.execute(select(Product.category_id, Product.tax_rate, func.count(Product.id))
                                        .where(Product.category_id.is_not(None))
                                        .group_by(Product.category_id, Product.tax_rate)).all():
        want = lookup.tax(lookup.by_id.get(cid))
        if want is not None and abs((rate or 0) - want) > 1e-9:
            out[cid] = out.get(cid, 0) + n
    return out
