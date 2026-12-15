"""Counter workflows: sales order entry, purchasing, books, sample catalogue."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from test_security_hardening import _login, app  # sets the isolated test env first

from optiflow import auth
from optiflow.db import get_engine, get_sessionmaker
from optiflow.models import (GRN, Backorder, Brand, Customer, CustomerAdvance,
                             Damage, JournalEntry, POLine, Product, PurchaseInvoice,
                             PurchaseOrder, Quotation, Sale, SalesOrder,
                             SalesOrderLine, Shift, Shop, StockMove, SyncState, User)
from optiflow.seed import SAMPLE_PRODUCTS, SAMPLES_REMOVED_KEY, remove_sample_catalog
from optiflow.services import purchasing
from optiflow.services.common import stock_on_hand
from optiflow.services.india import state_for_place


def _admin() -> TestClient:
    client = TestClient(app)
    _login(client, "admin", "OptiFlow#Admin1")
    return client


def _post_order(client, **form):
    form.setdefault("lines", json.dumps([{"product_id": 1, "qty": 1, "unit_price": 100}]))
    if form.get("customer_phone"):  # a new customer typed on the order needs their details
        form = {"customer_birth_date": "01/01/1990", "customer_gender": "f", "customer_place": "Kochi", **form}
    return client.post("/orders/new", data=form, follow_redirects=False)


def _order(resp) -> SalesOrder:
    assert resp.status_code == 303, resp.text
    with get_sessionmaker("main")() as db:
        return db.get(SalesOrder, int(resp.headers["location"].rsplit("/", 1)[1]))


def test_day_book_and_cash_book_open_without_dates():
    client = _admin()
    for path in ("/accounting/day-book", "/accounting/cash-book",
                 "/accounting/day-book?date=", "/accounting/day-book?date=rubbish",
                 "/accounting/export/day-book.csv", "/accounting/export/cash-book.csv"):
        assert client.get(path).status_code == 200, path


def test_cash_book_includes_the_to_day():
    client = _admin()
    with _till_open(1):
        r = client.post("/pos/checkout", data={"cart": json.dumps({
            "items": [{"product_id": 1, "qty": 1, "unit_price": 321.0}],
            "payments": [{"method": "cash", "amount": 369.15}]})}, follow_redirects=False)
    assert r.status_code == 303
    today = datetime.utcnow().strftime("%d/%m/%Y")
    page = client.get(f"/accounting/cash-book?from={today}&to={today}")
    assert "No cash movement" not in page.text
    assert "No journal entries" not in client.get("/accounting/day-book").text


def test_order_registers_new_customer_once_and_reuses_by_phone():
    client = _admin()
    first = _order(_post_order(client, customer_id="0", customer_name="Anu Thomas",
                               customer_phone="98470 12345"))
    again = _order(_post_order(client, customer_id="0", customer_name="Anu",
                               customer_phone="+98470-12345"))
    assert first.customer_id and first.customer_id == again.customer_id
    with get_sessionmaker("main")() as db:
        c = db.get(Customer, first.customer_id)
        assert (c.name, c.phone, c.email, c.place, c.notes) == ("Anu Thomas", "9847012345", "", "Kochi", "")
        assert c.code
    for q in ("anu tho", "98470 12", "984701"):
        hits = client.get("/api/customers/search", params={"q": q}).json()
        assert first.customer_id in [h["id"] for h in hits], q
    assert client.get("/api/customers/search", params={"q": "%"}).json() == []


def test_order_without_customer_and_rejected_order_leave_no_customer():
    client = _admin()
    assert _order(_post_order(client, customer_id="0")).customer_id is None
    r = _post_order(client, customer_name="Ghost Buyer", customer_phone="9000099999", lines="[]")
    assert r.status_code == 409
    assert _post_order(client, customer_name="Short", customer_phone="12").status_code == 409
    with get_sessionmaker("main")() as db:
        assert not db.execute(select(Customer).where(
            Customer.name.in_(["Ghost Buyer", "Short"]))).first()


def test_order_line_takes_product_details_and_lens_values():
    client = _admin()
    with get_sessionmaker("main")() as db:
        p = db.execute(select(Product).where(Product.sku == "LEN-Progressive")).scalar_one()
        pid, code, brand = p.id, p.barcode, p.brand.name
    o = _order(_post_order(client, expected_date="2026-12-24", lines=json.dumps([
        {"product_id": pid, "qty": 2, "unit_price": 900, "barcode": code,
         "rx_eye": "od", "rx_sph": -1.25, "rx_cyl": None, "rx_axis": 90, "rx_add": 1.5}])))
    assert o.expected_date == datetime(2026, 12, 24)
    with get_sessionmaker("main")() as db:
        ln = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalar_one()
        assert (ln.brand, ln.barcode, ln.rx_eye, ln.rx_sph, ln.rx_cyl, ln.rx_axis, ln.rx_add) == \
               (brand, code, "od", -1.25, None, 90, 1.5)


def test_order_form_markup():
    r = _admin().get("/orders/new")
    assert 'type="date" name="expected_date" value="20' in r.text
    assert "HSN" not in r.text[r.text.index('id="orderForm"'):]
    # the lines are a grid in the paper invoice's column order
    head = r.text[r.text.index('id="linesTable"'):r.text.index('</thead>')]
    cols = ["Del", "Barcode", "Category", "Brand", "Particulars", "Left/Right", "Sph", "Cyl", "Axis",
            "+Add", "Pd", "Qty", "Rate (MRP)", "Gross Value", "Disc%", "Disc. Value", "Net Value"]
    import re
    assert re.findall(r"<th[^>]*>([^<]+)</th>", head) == cols
    tpl = r.text[r.text.index('id="lineTpl"'):]
    order = [tpl.index(f'data-f="{k}"') for k in
             ("barcode", "type", "product", "eye", "sph", "cyl", "axis", "add", "pd", "qty", "price", "pct", "disc")]
    assert order == sorted(order)
    assert 'data-f="brand"' not in tpl and "so-ord" in tpl


def test_camera_is_allowed_only_on_the_order_screen():
    client = _admin()
    assert "camera=(self)" in client.get("/orders/new").headers["permissions-policy"]
    assert "camera=()" in client.get("/orders").headers["permissions-policy"]


def test_purchase_order_list_names_products_and_receipt_defaults_to_pending():
    client = _admin()
    with get_sessionmaker("main")() as db:
        # same product on two lines, as raised from a left + right lens order
        po = purchasing.create_po(db, shop_id=1, supplier_id=1, user_id=1, lines=[
            {"product_id": 10, "qty": 1, "unit_cost": 100},
            {"product_id": 10, "qty": 3, "unit_cost": 100},
            {"product_id": 11, "qty": 5, "unit_cost": 300}])
        db.commit()
        poid, names = po.id, [db.get(Product, i).name for i in (10, 11)]
    page = client.get("/purchasing").text
    assert all(n in page for n in names)

    form = client.get(f"/purchasing/grn/{poid}").text
    assert form.count('name="rq_10"') == 1
    assert 'name="rq_10" type="number" step="any" min="0" max="4" value="4"' in form
    assert 'name="rq_11" type="number" step="any" min="0" max="5" value="5"' in form

    def receive(*lines):
        return client.post(f"/purchasing/grn/{poid}", follow_redirects=False, data={
            "lines": json.dumps([{"product_id": p, "qty": q, "unit_cost": c} for p, q, c in lines])})

    assert receive((10, 4, 100), (11, 2, 300)).status_code == 303
    assert 'max="3" value="3"' in client.get(f"/purchasing/grn/{poid}").text
    assert receive((11, 4, 300)).status_code == 409      # more than is pending
    assert receive((11, 3, 300)).status_code == 303
    with get_sessionmaker("main")() as db:
        assert db.get(PurchaseOrder, poid).status == "received"
        assert [(l.qty, l.received_qty) for l in db.execute(
            select(POLine).where(POLine.po_id == poid).order_by(POLine.id)).scalars()] == \
            [(1, 1), (3, 3), (5, 5)]


def test_goods_are_received_into_the_shop_on_the_purchase_order():
    client = _admin()
    assert '<option value="1" selected>' in client.get("/purchasing/new").text
    with get_sessionmaker("main")() as db:
        p = Product(sku="SHOP-TEST", name="Shop test frame", price=500, cost=100)
        db.add(p)
        db.flush()
        pid, shop_name = p.id, db.get(Shop, 3).name
        db.add(StockMove(product_id=pid, shop_id=1, qty=10, unit_cost=100, reason="opening"))
        db.commit()
    lines = json.dumps([{"product_id": pid, "qty": 10, "unit_cost": 200}])
    r = client.post("/purchasing/new", follow_redirects=False,
                    data={"supplier_id": "1", "shop_id": "3", "lines": lines})
    poid = int(r.headers["location"].rsplit("/", 1)[1])
    assert f"stock goes to <b>{shop_name}</b>" in client.get(f"/purchasing/grn/{poid}").text
    assert client.post(f"/purchasing/grn/{poid}", data={"lines": lines},
                       follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        grn = db.execute(select(GRN).where(GRN.po_id == poid)).scalar_one()
        grn_id = grn.id
        assert grn.shop_id == 3
        assert (stock_on_hand(db, pid, 1), stock_on_hand(db, pid, 3)) == (10, 10)
        assert db.execute(select(JournalEntry.shop_id).where(
            JournalEntry.ref_type == "grn", JournalEntry.ref_id == grn_id)).scalars().all() == [3]
        # 10 @ 100 in shop 1 and 10 @ 200 in shop 3 share one product cost
        assert db.get(Product, pid).cost == 150
    assert shop_name in client.get("/purchasing/grns").text
    assert shop_name in client.get(f"/purchasing/{poid}").text

    r = client.post("/purchasing/invoices/new", follow_redirects=False, data={
        "supplier_id": "1", "grn_id": str(grn_id), "supplier_inv_no": "SHOP-3-BILL", "lines": lines})
    assert r.status_code == 303, r.text
    with get_sessionmaker("main")() as db:
        inv = db.get(PurchaseInvoice, int(r.headers["location"].rsplit("/", 1)[1]))
        assert (inv.shop_id, inv.po_id) == (3, poid)


def _stocked_product(sku: str, shop_id: int, qty: float, kind: str = "frame") -> int:
    with get_sessionmaker("main")() as db:
        p = Product(sku=sku, name=f"Product {sku}", price=100, cost=40, kind=kind)
        db.add(p)
        db.flush()
        db.add(StockMove(product_id=p.id, shop_id=shop_id, qty=qty, unit_cost=40, reason="opening"))
        db.commit()
        return p.id


def _sell(client, pid: int, qty: float = 1, till_shop: int | None = None, **cart):
    """Sell at the POS. The till must have an open shift, so one is opened for
    the sale's shop when none is (and closed again after), leaving shifts the
    test opened itself alone. till_shop names the shop when the cart doesn't."""
    with _till_open(int(cart.get("shop_id") or till_shop or 1)):
        return client.post("/pos/checkout", follow_redirects=False, data={"cart": json.dumps({
            "items": [{"product_id": pid, "qty": qty, "unit_price": 100}],
            "payments": [{"method": "cash", "amount": 100 * qty}], **cart})})


@contextmanager
def _till_open(shop_id: int):
    with get_sessionmaker("main")() as db:
        if db.execute(select(Shift).where(Shift.status == "open", Shift.shop_id == shop_id)).first():
            yield
            return
        shift = Shift(shop_id=shop_id, opening_float=0)
        db.add(shift)
        db.commit()
        shift_id = shift.id
    try:
        yield
    finally:
        with get_sessionmaker("main")() as db:
            db.get(Shift, shift_id).status = "closed"
            db.commit()


def _sale(resp) -> Sale:
    assert resp.status_code == 303, resp.text
    with get_sessionmaker("main")() as db:
        return db.get(Sale, int(resp.headers["location"].rsplit("/", 1)[1]))


def test_pos_sells_from_the_picked_shop_with_its_own_shift():
    client = _admin()
    pid = _stocked_product("PICK-POS", 2, 5)
    for shop in ("1", "2"):
        assert client.post("/pos/shift/open", data={"float": "50", "shop_id": shop},
                           follow_redirects=False).status_code == 303
    sale = _sale(_sell(client, pid, 2, shop_id=2))
    with get_sessionmaker("main")() as db:
        assert (stock_on_hand(db, pid, 1), stock_on_hand(db, pid, 2)) == (0, 3)
        assert sale.shop_id == 2 and db.get(Shift, sale.shift_id).shop_id == 2
        assert db.execute(select(JournalEntry.shop_id).where(
            JournalEntry.ref_type == "sale", JournalEntry.ref_id == sale.id)).scalars().first() == 2
        shop_name = db.get(Shop, 2).name
    assert shop_name in client.get(f"/pos/receipt/{sale.id}").text

    def search(**params):
        hits = client.get("/api/products/search", params={"q": "PICK-POS", **params}).json()
        return hits[0]["stock"]
    assert (search(shop_id=1), search(shop_id=2), search()) == (0, 3, 3)

    # closing shop 2's drawer leaves shop 1's open
    client.post("/pos/shift/close", data={"counted": "250", "shop_id": "2"})
    with get_sessionmaker("main")() as db:
        assert db.get(Shift, sale.shift_id).expected_cash == 250
        assert db.execute(select(Shift.shop_id).where(Shift.status == "open")).scalars().all() == [1]
    client.post("/pos/shift/close", data={"counted": "50", "shop_id": "1"})


def test_picked_shop_is_remembered_on_this_computer():
    client = _admin()
    assert '<option value="1" selected>' in client.get("/pos").text
    client.cookies.set("of_shop", "3")
    for page in ("/pos", "/orders/new", "/purchasing/new"):
        assert '<option value="3" selected>' in client.get(page).text, page
    assert _order(_post_order(client)).shop_id == 3
    for junk in ("999", "abc", "-1", "\u00b2"):
        client.cookies.delete("of_shop")
        page = client.get("/pos", headers={"cookie": f"of_session={client.cookies['of_session']}; of_shop={junk}".encode("latin-1")})
        assert '<option value="1" selected>' in page.text, junk


@_till_open(3)
def test_order_advance_and_delivery_use_the_order_shop():
    client = _admin()
    pid = _stocked_product("PICK-ORDER", 3, 4)
    order = _order(_post_order(client, shop_id="3", customer_name="Shop Three Buyer", customer_phone="9000012345",
                               lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 100}])))
    assert order.shop_id == 3
    client.post("/advances/add", data={"customer_id": order.customer_id, "order_id": order.id, "amount": "20"})
    with get_sessionmaker("main")() as db:
        assert db.execute(select(CustomerAdvance.shop_id).where(
            CustomerAdvance.order_id == order.id)).scalars().all() == [3]
        line = db.execute(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)).scalar_one()
        shop_name = db.get(Shop, 3).name
    assert client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line}": "1"},
                       follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        assert (stock_on_hand(db, pid, 1), stock_on_hand(db, pid, 3)) == (0, 3)
    for page in ("/orders", f"/orders/{order.id}", f"/orders/{order.id}/print"):
        assert shop_name in client.get(page).text, page


def test_user_tied_to_one_shop_cannot_sell_from_another():
    with get_sessionmaker("main")() as db:
        cashier = db.execute(select(User).where(User.username == "cashier")).scalar_one()
        cashier.shop_id, cashier.must_change_password = 2, False
        db.commit()
        token = auth.store.create(cashier)
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, token)
    client.cookies.set("of_shop", "3")
    try:
        page = client.get("/pos").text
        assert 'id="shopSel" name="shop_id" value="2"' in page and "<select id=\"shopSel\"" not in page
        pid = _stocked_product("PICK-LOCK", 2, 5)
        assert _sell(client, pid, shop_id=3).status_code == 403
        assert _post_order(client, shop_id="3").status_code == 403
        assert client.post("/pos/shift/open", data={"shop_id": "3"}).status_code == 403
        assert _sale(_sell(client, pid, till_shop=2)).shop_id == 2
    finally:
        with get_sessionmaker("main")() as db:
            db.get(User, cashier.id).shop_id = None
            db.commit()


def test_stock_corrections_change_the_picked_shop_only():
    client = _admin()
    pid = _stocked_product("PICK-ADJ", 1, 5)

    def on_hand():
        with get_sessionmaker("main")() as db:
            return stock_on_hand(db, pid, 1), stock_on_hand(db, pid, 2)

    note = "shelf count correction after audit"
    r = client.post("/inventory/adjust", follow_redirects=False, data={
        "product_id": pid, "qty": "4", "reason": "adjust", "note": note, "shop_id": "2"})
    assert r.headers["location"] == "/inventory" and on_hand() == (5, 4)
    r = client.post("/inventory/damages", follow_redirects=False, data={
        "product_id": pid, "qty": "1", "reason": "broken", "note": note, "shop_id": "2"})
    assert r.status_code == 303 and on_hand() == (5, 3)
    with get_sessionmaker("main")() as db:
        dmg = db.execute(select(Damage).where(Damage.product_id == pid)).scalar_one()
        shop_name = db.get(Shop, 2).name
    client.post(f"/inventory/damages/{dmg.id}/recover")
    assert dmg.shop_id == 2 and on_hand() == (5, 4)
    assert f"<td>{shop_name}</td>" in client.get("/inventory/damages").text
    assert f"<td>{shop_name}</td>" in client.get("/inventory/movements").text
    client.cookies.set("of_shop", "2")
    for page in ("/inventory/adjust", "/inventory/damages"):
        assert '<option value="2" selected>' in client.get(page).text, page


def test_admin_changes_the_shop_of_an_existing_user():
    client = _admin()
    with get_sessionmaker("main")() as db:
        manager = db.execute(select(User).where(User.username == "manager")).scalar_one()
        manager.must_change_password = False
        db.commit()
        token = auth.store.create(manager)
    other = TestClient(app)
    other.cookies.set(auth.SESSION_COOKIE, token)
    pid = _stocked_product("PICK-USER", 2, 5)
    fix = {"product_id": pid, "qty": "1", "reason": "adjust", "note": "found behind the counter", "shop_id": "3"}

    def set_shop(value, by=client):
        return by.post(f"/users/{manager.id}/shop", data={"shop_id": value}, follow_redirects=False).status_code

    assert set_shop("2", by=other) == 403                     # managers cannot lift their own limit
    assert set_shop("2") == 303                               # applies without signing in again
    assert 'id="shopSel" name="shop_id" value="2"' in other.get("/inventory/adjust").text
    assert other.post("/inventory/adjust", data=fix).status_code == 403
    assert other.post("/inventory/damages", data={**fix, "reason": "lost"}).status_code == 403
    for bad in ("999", "abc"):
        assert set_shop(bad) == 400, bad
    with get_sessionmaker("main")() as db:
        assert db.get(User, manager.id).shop_id == 2          # a refused change leaves it alone
    assert set_shop("") == 303
    assert '<select id="shopSel"' in other.get("/inventory/adjust").text


def test_quotation_and_backorder_follow_the_shop():
    client = _admin()
    client.cookies.set("of_shop", "2")
    client.post("/quotations", data={"note": "shop two quote"})
    with get_sessionmaker("main")() as db:
        assert db.execute(select(Quotation.shop_id).where(
            Quotation.note == "shop two quote")).scalar_one() == 2
    pid = _stocked_product("PICK-BACK", 1, 5)
    _sale(_sell(client, pid, 1, shop_id=2))       # shop 2 holds none of it
    with get_sessionmaker("main")() as db:
        assert db.execute(select(Backorder.shop_id).where(Backorder.product_id == pid)).scalars().all() == [2]
    assert client.post("/backorders/create-pos").status_code == 200
    with get_sessionmaker("main")() as db:
        po_id = db.execute(select(Backorder.po_id).where(Backorder.product_id == pid)).scalar_one()
        assert db.get(PurchaseOrder, po_id).shop_id == 2


def test_customer_place_does_not_disturb_the_gst_state():
    client = _admin()
    r = client.post("/customers/new", data={"name": "Place Test", "phone": "9000077777", "age": "40",
                                            "gender": "m", "place": "Kochi"}, follow_redirects=False)
    url = r.headers["location"]
    page = client.get(url).text
    assert "Place:" in page and "Kochi" in page and "State:" not in page
    cid = int(url.rsplit("/", 1)[1])
    with get_sessionmaker("main")() as db:
        assert db.get(Customer, cid).state == "Kerala"
    client.post(f"{url}/edit", data={"name": "Place Test", "phone": "9000077777",
                                     "place": "Aluva", "active": "on"})
    with get_sessionmaker("main")() as db:
        c = db.get(Customer, cid)
        assert (c.place, c.state) == ("Aluva", "Kerala")
    assert state_for_place("tamil nadu", "Kerala") == "Tamil Nadu"


def test_new_manufacturer_can_be_typed_on_a_product():
    client = _admin()
    for name, brand in (("Frame A", "Titan Eye"), ("Frame B", "titan eye")):
        r = client.post("/products", data={"name": name, "brand": brand, "kind": "frame",
                                           "barcode": f"BC-{name[-1]}"}, follow_redirects=False)
        assert r.status_code == 303
    assert client.post("/products", data={"name": "Dup", "barcode": "BC-A"}).status_code == 409
    with get_sessionmaker("main")() as db:
        assert len(db.execute(select(Brand).where(Brand.name.ilike("titan eye"))).all()) == 1
    assert '"Titan Eye"' in client.get("/orders/new").text


def test_data_reset_sits_under_others():
    from optiflow.templates_ctx import SIDEBAR
    for role, where in (("admin", [("Others", "Data Reset")]), ("manager", [])):
        hits = [(g["title"], i["label"]) for g in SIDEBAR[role]
                for i in g["items"] if i["path"] == "/reports/training"]
        assert hits == where
    assert "Data Reset" in _admin().get("/reports/training").text


def test_sample_catalogue_removal(tmp_path):
    src = sqlite3.connect(get_engine("main").url.database)
    dst = sqlite3.connect(tmp_path / "node.db")
    src.backup(dst)
    src.close()
    dst.close()
    eng = create_engine(f"sqlite:///{tmp_path / 'node.db'}")
    with sessionmaker(bind=eng)() as db:
        db.add(Product(sku="REAL-1", name="Our own frame"))
        renamed = db.execute(select(Product).where(Product.sku == "ACC-Case")).scalar_one()
        renamed.name = "Silvan hard case"
        db.add(StockMove(product_id=2, shop_id=1, qty=1, reason="grn"))
        db.commit()
        out = remove_sample_catalog(db)
        left = {p.sku: p for p in db.execute(select(Product)).scalars()}
        assert "REAL-1" in left and left["ACC-Case"].active      # not sample data
        assert left["FRM-RB5154"].active is False                # on a document: kept, hidden
        assert "SVC-FieldTest" not in left
        assert out["deleted"] + out["retired"] == len(SAMPLE_PRODUCTS) - 1
        assert db.get(SyncState, SAMPLES_REMOVED_KEY)
        assert (tmp_path / "node.before-sample-removal.db").exists()
    eng.dispose()


def test_pos_checkout_needs_an_open_shift():
    client = _admin()
    pid = _stocked_product("PICK-SHIFT", 1, 3)
    with get_sessionmaker("main")() as db:
        assert not db.execute(select(Shift).where(Shift.status == "open", Shift.shop_id == 1)).first()
        before = db.execute(select(Sale.id)).scalars().all()
    r = client.post("/pos/checkout", follow_redirects=False, data={"cart": json.dumps({
        "items": [{"product_id": pid, "qty": 1, "unit_price": 100}],
        "payments": [{"method": "cash", "amount": 100}], "shop_id": 1,
        "walkin_name": "No Shift", "walkin_phone": "9000000001"})})
    assert r.status_code == 409 and "Open a shift" in r.text
    with get_sessionmaker("main")() as db:
        assert db.execute(select(Sale.id)).scalars().all() == before
        assert stock_on_hand(db, pid, 1) == 3
        assert not db.execute(select(Customer).where(Customer.phone == "9000000001")).first()
    page = client.get("/pos").text
    assert 'id="checkoutBtn"' in page and 'id="holdBtn"' in page and 'id="custQ"' in page
    # with a shift the same cart goes through and is tied to that shift
    sale = _sale(_sell(client, pid, shop_id=1))
    assert sale.shift_id


def test_pos_page_sends_only_the_quick_tiles_and_looks_up_the_rest():
    client = _admin()
    pid = _stocked_product("PICK-LOOKUP", 2, 4)
    with get_sessionmaker("main")() as db:
        svc = db.execute(select(Product.id).where(Product.kind == "service")).scalars().first()
        cust = db.execute(select(Customer).where(Customer.active == True)).scalars().first()  # noqa: E712
        cust_name = cust.name
    page = client.get("/pos").text
    assert page.count('class="btn secondary pos-tile"') <= 12
    got = client.get("/api/pos/stock", params={"shop_id": 2, "ids": f"{pid},{svc},999999"}).json()
    assert got[str(pid)] == 4 and got.get(str(svc), "x") is None and "999999" not in got
    assert client.get("/api/pos/stock", params={"shop_id": 1, "ids": str(pid)}).json() == {str(pid): 0}
    assert client.get("/api/pos/stock", params={"ids": "abc"}).status_code == 400
    hits = client.get("/api/customers/search", params={"q": cust_name[:4]}).json()
    assert hits and "pts" in hits[0]
    # a customer picked on the new-customer screen comes back pre-filled
    assert f'"id": {cust.id}' in client.get(f"/pos?customer_id={cust.id}").text


def _rx_for(cid: int, **vals):
    from optiflow.models import Prescription
    with get_sessionmaker("main")() as db:
        rx = Prescription(customer_id=cid, shop_id=1, issued_on=datetime.utcnow(),
                          optometrist="Dr Test", **vals)
        db.add(rx)
        db.commit()
        return rx.id


def test_order_with_prescription_makes_a_lab_job_that_follows_the_order():
    from optiflow.models import LabJob
    client = _admin()
    with get_sessionmaker("main")() as db:
        cid = db.execute(select(Customer.id).where(Customer.active == True)).scalars().first()  # noqa: E712
    rx_id = _rx_for(cid, right_sphere=-2.0, right_cylinder=-0.5, right_axis=175,
                    left_sphere=-1.75, right_add=1.0, pd=63)
    listed = client.get(f"/api/customers/{cid}/prescriptions").json()
    assert listed[0]["id"] == rx_id and listed[0]["summary"] == "R -2.00 / -0.50 x 175  L -1.75  ADD +1.00  PD 63"
    assert listed[0]["od"]["axis"] == 175
    # the customer page links each prescription to a new order made to it
    assert f"/orders/new?customer_id={cid}&amp;prescription_id={rx_id}" in client.get(f"/customers/{cid}").text
    assert 'data-pick="%d"' % rx_id in client.get(f"/orders/new?prescription_id={rx_id}").text

    order = _order(_post_order(client, customer_id=str(cid), prescription_id=str(rx_id),
                               lab_job="1", lab_name="Zeiss Lab", expected_date="2026-12-20"))
    assert order.prescription_id == rx_id
    with get_sessionmaker("main")() as db:
        job = db.execute(select(LabJob).where(LabJob.order_id == order.id)).scalar_one()
        assert (job.customer_id, job.shop_id, job.prescription_id, job.lab_name, job.status) == \
            (cid, order.shop_id, rx_id, "Zeiss Lab", "ordered")
        assert job.rx_summary.startswith("R -2.00") and job.promised_on == order.expected_date
    page = client.get(f"/orders/{order.id}").text
    assert job.number in page and "R -2.00 / -0.50 x 175" in page and "Mark surfaced" in page
    assert order.number in client.get("/lab/jobs").text

    assert client.post(f"/orders/{order.id}/lab-status", data={"status": "ready"},
                       follow_redirects=False).status_code == 303
    assert client.post(f"/orders/{order.id}/lab-status", data={"status": "bogus"}).status_code == 400
    with get_sessionmaker("main")() as db:
        assert db.get(LabJob, job.id).ready_at is not None
        line_id = db.execute(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)).scalar_one()
    # handing the order over closes the lab job too
    client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line_id}": "1"})
    with get_sessionmaker("main")() as db:
        assert db.get(LabJob, job.id).status == "delivered"
        assert db.get(SalesOrder, order.id).status == "completed"


def test_lab_job_rules_on_orders():
    from optiflow.models import LabJob
    client = _admin()
    with get_sessionmaker("main")() as db:
        a, b = db.execute(select(Customer.id).where(Customer.active == True).limit(2)).scalars().all()  # noqa: E712
    other_rx = _rx_for(b, right_sphere=-1.0)
    # someone else's prescription is refused
    assert _post_order(client, customer_id=str(a), prescription_id=str(other_rx)).status_code == 409
    # a lab job needs a customer
    assert _post_order(client, customer_id="0", lab_job="1").status_code == 409
    # no lab job unless asked; one can be made later, once, and cancelling the order cancels it
    lens = _stocked_product("LABRULE-LENS", 1, 1, kind="lens")
    order = _order(_post_order(client, customer_id=str(a), lines=json.dumps([
        {"product_id": lens, "qty": 1, "unit_price": 100, "rx_eye": "os", "rx_sph": -1.25}])))
    with get_sessionmaker("main")() as db:
        assert not db.execute(select(LabJob).where(LabJob.order_id == order.id)).first()
    for _ in range(2):
        assert client.post(f"/orders/{order.id}/lab-job", data={"lab_name": ""},
                           follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        jobs = db.execute(select(LabJob).where(LabJob.order_id == order.id)).scalars().all()
        assert len(jobs) == 1 and jobs[0].lab_name == "in-store" and jobs[0].rx_summary == "L -1.25"
    client.post(f"/orders/{order.id}/cancel")
    with get_sessionmaker("main")() as db:
        assert db.get(LabJob, jobs[0].id).status == "cancelled"


def test_pos_split_payment_cash_and_digital_wallet():
    from optiflow.models import Account, JournalLine, Payment, Receivable
    client = _admin()
    pid = _stocked_product("SPLIT-POS", 1, 3)
    with get_sessionmaker("main")() as db:
        db.get(Product, pid).tax_rate = 0
        db.commit()
    # 100 due: 60 cash + 50 wallet, so 10 change comes back out of the cash
    sale = _sale(_sell(client, pid, 1, payments=[{"method": "cash", "amount": 60},
                                                 {"method": "wallet", "amount": 50}]))
    with get_sessionmaker("main")() as db:
        pays = {p.method: p.amount for p in db.execute(
            select(Payment).where(Payment.sale_id == sale.id)).scalars()}
        assert pays == {"cash": 50, "wallet": 50}
        assert sale.payment_method == "mixed"
        assert db.execute(select(Receivable).where(Receivable.sale_id == sale.id)).first() is None
        entry = db.execute(select(JournalEntry.id).where(
            JournalEntry.ref_type == "sale", JournalEntry.ref_id == sale.id)).scalar_one()
        debits = {code: d for code, d in db.execute(
            select(Account.code, JournalLine.debit).join(Account, Account.id == JournalLine.account_id)
            .where(JournalLine.entry_id == entry, JournalLine.debit > 0,
                   Account.code.in_(["1100", "1110", "1200"]))).all()}
        assert debits == {"1100": 50, "1110": 50}
    import re
    receipt = re.sub(r"<[^>]+>", " ", client.get(f"/pos/receipt/{sale.id}").text)
    assert re.search(r"Digital wallet\s+50\.00", receipt)


def test_pos_cart_shows_barcode_and_brand_and_no_seller_rates():
    client = _admin()
    with get_sessionmaker("main")() as db:
        brand = Brand(name="Splitvue")
        db.add(brand)
        db.flush()
        p = Product(sku="BRAND-POS", barcode="8900001112223", name="Brand frame",
                    price=100, brand_id=brand.id)
        db.add(p)
        db.commit()
        item = p.item_no
        shop = db.execute(select(Shop).where(Shop.barcode_no == "01")).scalars().first()
    # the maker's code on the box finds it; the cart shows the shop's own barcode
    hit = client.get("/api/products/search", params={"q": "8900001112223", "shop_id": shop.id}).json()
    assert len(hit) == 1 and (hit[0]["barcode"], hit[0]["brand"]) == ("01" + item, "Splitvue")
    page = client.get("/pos").text
    assert "<th>Barcode</th><th>Item</th><th>Brand</th><th>Qty</th>" in page
    assert 'data-m="wallet"' in page and 'data-m="transfer"' not in page and 'data-m="credit"' not in page
    import re
    seller_box = page.split('id="sellerSel"', 1)[1].split("</select>", 1)[0]
    assert not re.search(r"\d%\)", seller_box)


def test_pos_sale_is_listed_as_a_delivered_sales_order():
    client = _admin()
    pid = _stocked_product("POS-SO", 1, 5)
    sale = _sale(_sell(client, pid, qty=2, discount=10))
    assert sale.order_id
    with get_sessionmaker("main")() as db:
        order = db.get(SalesOrder, sale.order_id)
        lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars().all()
        assert (order.status, order.delivery_status) == ("completed", "delivered")
        assert order.note == f"POS sale {sale.number}" and order.shop_id == sale.shop_id
        assert order.total == order.amount_paid == sale.total
        # subtotal is the taxable value: 190 paid, 15% GST inside it
        assert (order.discount, order.subtotal, order.total) == (10, 165.22, 190)
        assert [(l.product_id, l.qty, l.delivered_qty) for l in lines] == [(pid, 2, 2)]
        # the order books nothing: one stock move and one journal entry, both the sale's
        assert len(db.execute(select(StockMove).where(StockMove.product_id == pid,
                                                      StockMove.reason == "sale")).all()) == 1
        assert stock_on_hand(db, pid, 1) == 3
        assert len(db.execute(select(JournalEntry).where(
            JournalEntry.ref_type == "sale", JournalEntry.ref_id == sale.id)).all()) == 1
    listed = client.get("/orders", params={"q": order.number}).text
    assert order.number in listed and ">POS</span>" in listed
    page = client.get(f"/orders/{order.id}").text
    assert sale.number in page and "Deliver Now" not in page


def test_earlier_pos_sales_get_their_order_once():
    from optiflow.services import orders as order_svc
    from optiflow.services import sales as sales_svc
    pid = _stocked_product("POS-OLD", 1, 5)
    with get_sessionmaker("main")() as db:
        shift = Shift(shop_id=1, opening_float=0, status="closed")
        db.add(shift)
        db.flush()
        till = sales_svc.create_sale(db, shop_id=1, cashier_id=1, payments=[{"method": "cash", "amount": 100}],
                                     items=[{"product_id": pid, "qty": 1, "unit_price": 100}])
        till.shift_id = shift.id
        other = sales_svc.create_sale(db, shop_id=1, cashier_id=1, payments=[{"method": "cash", "amount": 100}],
                                      items=[{"product_id": pid, "qty": 1, "unit_price": 100}])
        db.commit()
        assert order_svc.backfill_pos_orders(db) >= 1
        db.commit()
        assert db.get(Sale, till.id).order_id and db.get(Sale, other.id).order_id is None
        made = db.get(SalesOrder, db.get(Sale, till.id).order_id)
        assert (made.status, made.total) == ("completed", db.get(Sale, till.id).total)
        assert order_svc.backfill_pos_orders(db) == 0


def _paid_order(client, phone: str, price: float = 100, qty: int = 1, sku: str = ""):
    """An order with no tax, so its total is price x qty. Returns (order, line id)."""
    pid = _stocked_product(f"PAY-{phone}{sku}", 1, 10)
    order = _order(_post_order(client, shop_id="1", customer_name=f"Payer {phone}", customer_phone=phone,
                               lines=json.dumps([{"product_id": pid, "qty": qty, "unit_price": price, "tax_rate": 0}])))
    with get_sessionmaker("main")() as db:
        return order, db.execute(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)).scalar_one()


def _money(order_id: int) -> dict:
    from optiflow.services.orders import order_money
    with get_sessionmaker("main")() as db:
        return order_money(db, db.get(SalesOrder, order_id))


def test_order_page_takes_an_advance_then_the_balance():
    from optiflow.models import Payment
    client = _admin()
    order, line = _paid_order(client, "9000055501")
    url = f"/orders/{order.id}"

    def collect(amount, **form):
        return client.post(f"{url}/collect", data={"amount": str(amount), **form}, follow_redirects=False).status_code
    page = client.get(url).text
    assert page.count('name="amount"') == 1 and "Take an advance" in page and "Collect the balance" not in page
    assert collect(120) == 400 and collect(0) == 400            # no more than is due
    assert collect(40, method="wallet") == 303
    page = client.get(url).text
    assert "Collect the balance" in page and "Take an advance" not in page
    assert 'value="60.00"' in page and "Digital wallet" in page
    assert collect(61) == 400
    # goods go out with money still owing: the rest is collected on the same page
    client.post(f"{url}/deliver", data={f"deliver_{line}": "1"})
    assert (_money(order.id)["due"], _money(order.id)["paid"]) == (60, 40)
    assert "Collect the balance" in client.get(url).text
    sale_id = _rows_one(select(Sale.id).where(Sale.order_id == order.id))
    assert "Balance: <b>₹60" in client.get(f"/payments/{sale_id}").text   # the advance counts as paid
    assert collect(60, method="card") == 303
    with get_sessionmaker("main")() as db:
        assert [(p.method, p.amount) for p in db.execute(
            select(Payment).where(Payment.sale_id == sale_id)).scalars()] == [("card", 60)]
    page = client.get(url).text
    assert "fully paid" in page and 'name="amount"' not in page
    assert collect(1) == 400


def _rows_one(stmt):
    with get_sessionmaker("main")() as db:
        return db.execute(stmt).scalar_one()


@_till_open(1)
def test_money_on_one_order_is_not_spent_on_another():
    client = _admin()
    first, line1 = _paid_order(client, "9000055502")
    second, _ = _paid_order(client, "9000055502", price=200, sku="B")
    assert first.customer_id == second.customer_id
    client.post(f"/orders/{second.id}/collect", data={"amount": "80"})
    client.post(f"/orders/{first.id}/deliver", data={f"deliver_{line1}": "1"})
    assert (_money(first.id)["due"], _money(second.id)["held"]) == (100, 80)


def test_cancelled_order_gives_the_advance_back():
    client = _admin()
    order, _ = _paid_order(client, "9000055503")
    client.post(f"/orders/{order.id}/collect", data={"amount": "30", "method": "card"})
    client.post(f"/orders/{order.id}/cancel")
    assert "still held" in client.get(f"/orders/{order.id}").text
    assert client.post(f"/orders/{order.id}/collect", data={"amount": "5"}).status_code == 400
    adv = _rows_one(select(CustomerAdvance.id).where(CustomerAdvance.order_id == order.id))
    r = client.post(f"/advances/{adv}/refund", data={"from_order": "1", "method": "card"}, follow_redirects=False)
    assert r.headers["location"].endswith(f"/orders/{order.id}") and _money(order.id)["held"] == 0


@_till_open(1)
def test_part_delivered_order_cannot_be_cancelled_from_its_page():
    client = _admin()
    order, line = _paid_order(client, "9000055504", qty=2)
    assert f"/orders/{order.id}/cancel" in client.get(f"/orders/{order.id}").text
    client.post(f"/orders/{order.id}/collect", data={"amount": "150"})
    client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line}": "1"})
    m = _money(order.id)
    assert (m["paid"], m["due"], m["held"]) == (150, 50, 50)
    assert f"/orders/{order.id}/cancel" not in client.get(f"/orders/{order.id}").text


def test_shift_close_counts_cash_taken_on_orders_and_refunds():
    client = _admin()
    before, _ = _paid_order(client, "9000055510")
    assert client.post(f"/orders/{before.id}/collect", data={"amount": "11"}).status_code == 409
    client.post("/pos/shift/open", data={"float": "50", "shop_id": "1"})
    order, line = _paid_order(client, "9000055511")
    url = f"/orders/{order.id}"
    client.post(f"{url}/collect", data={"amount": "40"})                     # +40 cash advance
    client.post(f"{url}/collect", data={"amount": "10", "method": "wallet"})  # not in the drawer
    client.post(f"{url}/deliver", data={f"deliver_{line}": "1"})
    client.post(f"{url}/collect", data={"amount": "50"})                     # +50 cash balance
    other, _ = _paid_order(client, "9000055512")
    client.post(f"/orders/{other.id}/collect", data={"amount": "20"})        # +20, then -20
    adv = _rows_one(select(CustomerAdvance.id).where(CustomerAdvance.order_id == other.id))
    client.post(f"/advances/{adv}/refund", data={"method": "cash"})
    far = _order(_post_order(client, shop_id="2", customer_name="Far", customer_phone="9000055513"))
    assert client.post(f"/orders/{far.id}/collect", data={"amount": "5"}).status_code == 409
    with _till_open(2):
        assert client.post(f"/orders/{far.id}/collect", data={"amount": "5"}, follow_redirects=False).status_code == 303
    pid = _stocked_product("DRAWER", 1, 5)
    with get_sessionmaker("main")() as db:
        db.get(Product, pid).tax_rate = 0
        db.commit()
    _sale(_sell(client, pid, 1, shop_id=1))                                  # +100 till sale
    gone = _sale(_sell(client, pid, 1, shop_id=1))                           # +100, then refunded
    client.post(f"/pos/refund/{gone.id}")
    page = client.post("/pos/shift/close", data={"counted": "235", "shop_id": "1"}).text
    assert "₹5.00 short" in page
    with get_sessionmaker("main")() as db:
        shift = db.execute(select(Shift).where(Shift.shop_id == 1).order_by(Shift.id.desc()).limit(1)).scalar_one()
        assert (shift.expected_cash, shift.counted_cash) == (50 + 40 + 50 + 100, 235)


@_till_open(1)
def test_editing_an_order_keeps_its_advance_safe():
    client = _admin()
    order, line = _paid_order(client, "9000055520", qty=2)
    client.post(f"/orders/{order.id}/collect", data={"amount": "60"})
    with get_sessionmaker("main")() as db:
        pid = db.get(SalesOrderLine, line).product_id
    form = {"lines": json.dumps([{"product_id": pid, "qty": 1, "unit_price": 100, "tax_rate": 0}])}
    # someone else's order now? not while the first customer's money is on it
    moved = client.post(f"/orders/{order.id}/edit", follow_redirects=False,
                        data={**form, "customer_name": "Someone Else", "customer_phone": "9000055521"})
    assert moved.status_code == 409
    assert client.post(f"/orders/{order.id}/edit", follow_redirects=False,
                       data={**form, "customer_id": str(order.customer_id)}).status_code == 303
    assert (_money(order.id)["paid"], _money(order.id)["due"]) == (60, 40)
    new_line = _rows_one(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id))
    client.post(f"/orders/{order.id}/deliver", data={f"deliver_{new_line}": "1"})
    sale_id = _rows_one(select(Sale.id).where(Sale.order_id == order.id))
    import re
    receipt = re.sub(r"<[^>]+>|\s+", " ", client.get(f"/pos/receipt/{sale_id}").text)
    assert re.search(r"Advance used\s+60\.00", receipt) and re.search(r"Balance due\s+40\.00", receipt)
