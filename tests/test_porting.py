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


def _books_file(db, debit=500.0, credit=500.0, supplier_ref=1, code="PORT-S") -> dict:
    """Opening stock and a supplier balance, as the old-data import file carries them."""
    from optiflow.models import Account, JournalEntry, JournalLine, Payable, Supplier
    accs = []
    for n, acc_code in enumerate(("1300", "2100"), 1):
        here = db.execute(select(Account).where(Account.code == acc_code)).scalar_one()
        # another machine's chart: same code, its own uuid and id
        accs.append({c.name: porting._jsonable(getattr(here, c.name)) for c in Account.__table__.columns}
                    | {"id": 900 + n, "uuid": f"e{n}" * 16})
    sup = _template(db, Supplier, code="TEMPLATE-S", name="Port Supplier") | {"id": 1, "uuid": "f1" * 16, "code": code}
    je = _template(db, JournalEntry, memo="Opening", source="opening") | {"id": 1, "uuid": "f2" * 16}
    lines = [_template(db, JournalLine, entry_id=1, account_id=901, debit=debit, credit=0) | {"id": 1, "uuid": "f3" * 16},
             _template(db, JournalLine, entry_id=1, account_id=902, debit=0, credit=credit) | {"id": 2, "uuid": "f4" * 16}]
    pay = _template(db, Payable, supplier_id=supplier_ref, amount=credit, number="Opening balance") | {"id": 1, "uuid": "f5" * 16}
    return _doc(accounts=accs, suppliers=[sup], journal_entries=[je], journal_lines=lines, payables=[pay])


def _counts(db):
    from optiflow.models import JournalEntry, Payable, Supplier
    return tuple(db.execute(select(func.count(m.id))).scalar() for m in (JournalEntry, Payable, Supplier))


def test_merge_brings_opening_books_onto_this_machines_accounts():
    from optiflow.models import Account, JournalEntry, JournalLine, Payable, Supplier
    with get_sessionmaker("main")() as db:
        n_accounts = db.execute(select(func.count(Account.id))).scalar()
        doc = _books_file(db)
        for _ in range(2):
            porting.restore(db, doc, mode="merge")
        assert db.execute(select(func.count(Account.id))).scalar() == n_accounts
        je = db.execute(select(JournalEntry).where(JournalEntry.uuid == "f2" * 16)).scalar_one()
        codes = {db.get(Account, l.account_id).code: (l.debit, l.credit)
                 for l in db.execute(select(JournalLine).where(JournalLine.entry_id == je.id)).scalars()}
        assert codes == {"1300": (500.0, 0.0), "2100": (0.0, 500.0)}
        pay = db.execute(select(Payable).where(Payable.uuid == "f5" * 16)).scalar_one()
        assert db.get(Supplier, pay.supplier_id).code == "PORT-S"


def test_a_file_pointing_at_a_record_it_does_not_carry_is_refused_whole():
    with get_sessionmaker("main")() as db:
        before = _counts(db)
        doc = _books_file(db, supplier_ref=77, code="PORT-S2")  # no supplier 77 in the file
        doc["tables"]["journal_entries"]["rows"][0]["uuid"] = "a9" * 16
        try:
            porting.restore(db, doc, mode="merge")
        except porting.ImportRefused as e:
            assert "suppliers id 77" in str(e)
        else:
            raise AssertionError("import should have been refused")
        assert _counts(db) == before


def test_a_journal_entry_that_does_not_balance_is_refused_whole():
    with get_sessionmaker("main")() as db:
        before = _counts(db)
        doc = _books_file(db, debit=500.0, credit=450.0, code="PORT-S3")
        for t in ("journal_entries", "journal_lines", "payables", "suppliers"):
            for n, r in enumerate(doc["tables"][t]["rows"]):
                r["uuid"] = f"b{n}{t[:2]}".ljust(32, "0")
        try:
            porting.restore(db, doc, mode="merge")
        except porting.ImportRefused as e:
            assert "debits and credits do not match" in str(e)
        else:
            raise AssertionError("import should have been refused")
        assert _counts(db) == before


def test_books_check_pairs_records_with_accounts():
    with get_sessionmaker("main")() as db:
        names = {c["name"]: c for c in porting.books_check(db)}
        assert {"Trial balance", "Stock value", "Owed to suppliers", "Owed by customers"} <= set(names)
        assert names["Trial balance"]["ok"]
