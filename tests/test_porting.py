"""Merging a port file links new rows to the ids they get on this machine."""
from __future__ import annotations

from sqlalchemy import func, select

from test_counter_workflows import app  # noqa: F401  (sets up the isolated database)

from optiflow.db import get_sessionmaker
from optiflow.models import Brand, Category, Product, StockMove
from optiflow.services import porting
from optiflow.services.common import stock_on_hand


def _doc(**tables) -> dict:
    return {"format": porting.FORMAT, "format_version": 1,
            "tables": {t: {"count": len(rows), "rows": rows} for t, rows in tables.items()}}


def _template(db, model, **values) -> dict:
    """A complete row as another machine would export it, without leaving it here."""
    obj = model(**values)
    db.add(obj)
    db.flush()
    row = {c.name: porting._jsonable(getattr(obj, c.name)) for c in model.__table__.columns}
    db.rollback()
    return row


def _file(db) -> dict:
    """ids 1 on the other machine, which belong to something else here."""
    cat = _template(db, Category, name="port-cat") | {"id": 1, "uuid": "c1" * 16, "name": "Frames"}
    brand = _template(db, Brand, name="Port Brand") | {"id": 1, "uuid": "b1" * 16}
    prod = _template(db, Product, sku="PORT-1", name="Ported frame") | {
        "id": 1, "uuid": "a1" * 16, "brand_id": 1, "category_id": 1}
    move = _template(db, StockMove, product_id=1, shop_id=1, qty=7, reason="opening") | {"id": 1, "uuid": "d1" * 16}
    return _doc(stock_moves=[move], products=[prod], brands=[brand], categories=[cat])


def test_merge_links_new_rows_to_each_other_and_can_be_repeated():
    with get_sessionmaker("main")() as db:
        db.add_all([Brand(name="Already here"), Product(sku="HERE-1", name="Already here")])
        if not db.execute(select(Category).where(Category.name == "Frames")).scalar():
            db.add(Category(name="Frames"))
        db.commit()
        first = db.execute(select(Product).order_by(Product.id)).scalars().first()
        before = (first.id, stock_on_hand(db, first.id, 1))
        doc = _file(db)
        for _ in range(2):
            porting.restore(db, doc, mode="merge")
            p = db.execute(select(Product).where(Product.sku == "PORT-1")).scalar_one()
            assert p.brand.name == "Port Brand"
            assert p.category.name == "Frames"
            assert stock_on_hand(db, p.id, 1) == 7
            assert stock_on_hand(db, before[0], 1) == before[1]
            assert db.execute(select(func.count(Category.id)).where(Category.name == "Frames")).scalar() == 1


def test_merge_keeps_a_product_already_entered_under_the_same_code():
    with get_sessionmaker("main")() as db:
        db.add(Product(sku="PORT-2", name="Typed in here", price=50))
        db.commit()
        mine = db.execute(select(Product).where(Product.sku == "PORT-2")).scalar_one().id
        prod = _template(db, Product, sku="PORT-X", name="From file", price=99) | {"id": 1, "uuid": "a2" * 16, "sku": "PORT-2"}
        move = _template(db, StockMove, product_id=1, shop_id=1, qty=3, reason="opening") | {"id": 1, "uuid": "d2" * 16}
        porting.restore(db, _doc(products=[prod], stock_moves=[move]), mode="merge")
        db.expire_all()
        assert (db.get(Product, mine).name, db.get(Product, mine).price) == ("Typed in here", 50)
        assert stock_on_hand(db, mine, 1) == 3
