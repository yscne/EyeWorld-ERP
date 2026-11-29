"""In-store barcode management (EAN-13).

Barcode values use the 200-299 GS1 in-store range: the first 12 digits encode
the product id; the 13th is the check digit. Existing supplier barcodes on
products are never overwritten; only empty ones are filled.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product
from .sync_capture import capture


def ean13_check_digit(twelve: str) -> int:
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(twelve))
    return (10 - total % 10) % 10


def ean13_for_product(product_id: int) -> str:
    body = f"200{product_id:09d}"     # 200-prefix in-store range, 12 digits
    return f"{body}{ean13_check_digit(body)}"


def is_valid_ean13(code: str) -> bool:
    return (len(code) == 13 and code.isdigit()
            and ean13_check_digit(code[:12]) == int(code[-1]))


def generate_missing(session: Session) -> list[Product]:
    """Assign in-store EAN-13 codes to products that have none. Existing
    values (supplier codes) are left untouched; duplicates are rejected."""
    products = session.execute(
        select(Product).order_by(Product.id)).scalars().all()
    taken: dict[str, int] = {}
    for p in products:
        if p.barcode:
            taken[p.barcode] = p.id
    updated = []
    for p in products:
        if p.barcode:
            continue
        code = ean13_for_product(p.id)
        owner = taken.get(code)
        if owner and owner != p.id:
            raise ValueError(f"barcode {code} already on product {owner}")
        p.barcode = code
        taken[code] = p.id
        capture(session, p, "update")
        updated.append(p)
    session.flush()
    return updated


def validate_unique(session: Session, code: str, product_id: int) -> str | None:
    """Return an error message if code is taken/invalid, else None."""
    if code and not is_valid_ean13(code):
        return f"{code} is not a valid EAN-13 check digit"
    if code:
        clash = session.execute(
            select(Product).where(Product.barcode == code,
                                  Product.id != product_id)
            .limit(1)).scalars().first()
        if clash:
            return f"{code} already assigned to {clash.sku}"
    return None
