"""Damage / loss register.

Recording a damage moves stock out of the ledger (reason "damage") and posts
the cost to Inventory Shrinkage (5170) against the product-kind inventory
account, so the P&L reflects losses immediately. Write-off is the approval
step (no extra posting); recovery reverses both the stock move and the GL.
"""
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Damage, Product, StockMove
from . import accounting
from .finance import next_number
from .sync_capture import capture, txn

REASONS = ("damaged", "broken", "scratched", "expired", "lost", "theft", "other")

INVENTORY_ACC = {
    "frame": "1300", "sunglasses": "1305", "lens": "1310",
    "contact_lens": "1315", "solution": "1320", "accessory": "1325",
}
DEFAULT_INVENTORY_ACC = "1330"   # spare parts / anything unclassified
SHRINKAGE_ACC = "5170"


def inventory_account(product: Product) -> str:
    # GRNs, sales, and stock counts all post inventory to 1300
    return "1300"


def register(db: Session, shop_id: int | None = None, limit: int = 200):
    q = select(Damage).order_by(Damage.id.desc()).limit(limit)
    if shop_id:
        q = q.where(Damage.shop_id == shop_id)
    return db.execute(q).scalars().all()


def reason_totals(db: Session) -> dict[str, float]:
    """Loss value by reason (all statuses) for the register chart."""
    rows = db.execute(
        select(Damage.reason,
               func.coalesce(func.sum(Damage.qty * Damage.unit_cost), 0))
        .where(Damage.status != "recovered")
        .group_by(Damage.reason)).all()
    return {r: round(float(v), 2) for r, v in rows}


def record(db: Session, *, product_id: int, qty: float, reason: str = "damaged",
           note: str = "", shop_id: int = 1, serial_id: int | None = None,
           user_id: int | None = None) -> Damage:
    product = db.get(Product, product_id)
    if not product:
        raise ValueError("product not found")
    if product.kind == "service":
        raise ValueError("services cannot be damaged; adjust stock instead")
    qty = float(qty)
    if qty <= 0:
        raise ValueError("damage quantity must be positive")
    if reason not in REASONS:
        raise ValueError(f"reason must be one of: {', '.join(REASONS)}")

    total_cost = round(qty * float(product.cost or 0), 2)
    with txn_ctx() as t:
        dmg = Damage(
            number=next_number(db, Damage, "DMG"),
            product_id=product_id, shop_id=shop_id,
            qty=qty, unit_cost=float(product.cost or 0), reason=reason,
            serial_id=serial_id, note=note, status="recorded",
            reported_by=user_id,
        )
        db.add(dmg)
        db.flush()

        move = StockMove(
            product_id=product_id, shop_id=shop_id, qty=-qty,
            unit_cost=float(product.cost or 0), reason="damage",
            ref_type="damage", ref_id=dmg.id, ref_uuid=dmg.uuid,
            note=f"{dmg.number}: {reason}",
        )
        db.add(move)
        db.flush()
        capture(db, move, "insert", t)

        if total_cost > 0:
            accounting.post(
                db, f"Damage {dmg.number}: {product.name} x{qty} ({reason})",
                [(SHRINKAGE_ACC, total_cost, 0),
                 (inventory_account(product), 0, total_cost)],
                source="damage", ref_type="damage", ref_id=dmg.id,
                ref_uuid=dmg.uuid, shop_id=shop_id, user_id=user_id or 0,
            )
        capture(db, dmg, "insert", t)
    return dmg


def write_off(db: Session, damage_id: int, user_id: int | None = None) -> Damage:
    dmg = db.get(Damage, damage_id)
    if not dmg:
        raise ValueError("damage record not found")
    if dmg.status != "recorded":
        raise ValueError(f"cannot write off a {dmg.status} record")
    with txn_ctx() as t:
        dmg.status = "written_off"
        dmg.closed_by = user_id
        dmg.closed_at = datetime.utcnow()
        db.flush()
        capture(db, dmg, "update", t)
    return dmg


def recover(db: Session, damage_id: int, user_id: int | None = None) -> Damage:
    """Goods came back (e.g. 'lost' found): restore stock and reverse GL."""
    dmg = db.get(Damage, damage_id)
    if not dmg:
        raise ValueError("damage record not found")
    if dmg.status != "recorded":
        raise ValueError(f"cannot recover a {dmg.status} record")
    product = db.get(Product, dmg.product_id)
    total_cost = round(float(dmg.qty) * float(dmg.unit_cost), 2)
    with txn_ctx() as t:
        move = StockMove(
            product_id=dmg.product_id, shop_id=dmg.shop_id, qty=dmg.qty,
            unit_cost=dmg.unit_cost, reason="damage_reversal",
            ref_type="damage", ref_id=dmg.id, ref_uuid=dmg.uuid,
            note=f"{dmg.number} recovered",
        )
        db.add(move)
        db.flush()
        capture(db, move, "insert", t)
        if total_cost > 0 and product:
            accounting.post(
                db, f"Damage recovery {dmg.number}: {product.name} x{dmg.qty}",
                [(inventory_account(product), total_cost, 0),
                 (SHRINKAGE_ACC, 0, total_cost)],
                source="damage", ref_type="damage", ref_id=dmg.id,
                ref_uuid=dmg.uuid, shop_id=dmg.shop_id, user_id=user_id or 0,
            )
        from .shop_supply import charge_again
        charge_again(db, dmg.id, user_id)      # credited to the shop when it did not arrive
        dmg.status = "recovered"
        dmg.closed_by = user_id
        dmg.closed_at = datetime.utcnow()
        db.flush()
        capture(db, dmg, "update", t)
    return dmg


def txn_ctx():
    """Re-export of sync_capture.txn so callers share one transaction id."""
    from .sync_capture import txn
    return txn()
