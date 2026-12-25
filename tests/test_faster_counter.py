"""Rates that nobody can change while selling, the receipt that leads to the next
order, HSN on every paper, going back, and the letters on frame tags."""
import json
import re

import pytest
from sqlalchemy import select

from optiflow.db import get_sessionmaker
from optiflow.models import (Category, Customer, CustomerAdvance, Product, Quotation, QuotationLine, SalesOrder,
                             SalesOrderLine)
from test_counter_workflows import _admin, _order, _stocked_product, _till_open
from test_ho_hub_and_reservation import _shop_user


def _db():
    return get_sessionmaker("main")()


def _new(client, lines, **form):
    """The order form as posted, without the helper that fits product prices to the lines."""
    form = {"shop_id": "1", "lines": json.dumps(lines), **form}
    return client.post("/orders/new", data=form, follow_redirects=False)


def _customer(name="Counter Person", phone="9847100001") -> int:
    with _db() as db:
        c = db.execute(select(Customer).where(Customer.phone == phone)).scalars().first() or Customer(name=name, phone=phone, place="Kochi")
        db.add(c)
        db.commit()
        return c.id


def _lines(order_id):
    with _db() as db:
        return list(db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order_id).order_by(SalesOrderLine.id)).scalars())


# --------------------------------------------------------------- fixed rates
def test_nobody_can_change_a_rate_on_an_order_only_give_a_discount():
    pid = _stocked_product("FIX-RATE", 1, 9)
    admin = _admin()
    with _shop_user(1) as shop:
        for who in (admin, shop):
            for typed in (90, 110, 1):
                r = _new(who, [{"product_id": pid, "qty": 1, "unit_price": typed}])
                assert r.status_code == 409 and "fixed at 100.00" in r.text, (typed, r.text)
            o = _order(_new(who, [{"product_id": pid, "qty": 1, "unit_price": 100, "discount": 5}]))
            assert o.total == 95
            assert _order(_new(who, [{"product_id": pid, "qty": 1}])).total == 100      # no rate sent: its own
    with _db() as db:
        assert db.get(Product, pid).price == 100


def test_an_order_keeps_the_rate_it_was_sold_at_when_the_product_gets_dearer():
    pid = _stocked_product("FIX-KEEP", 1, 9)
    client = _admin()
    o = _order(_new(client, [{"product_id": pid, "qty": 1, "unit_price": 100}]))
    with _db() as db:
        db.get(Product, pid).price = 150
        db.commit()

    def edit(price):
        return client.post(f"/orders/{o.id}/edit", follow_redirects=False, data={
            "lines": json.dumps([{"product_id": pid, "qty": 2, "unit_price": price}])})
    assert edit(120).status_code == 409
    assert edit(100).status_code == 303 and _lines(o.id)[0].unit_price == 100
    assert edit(150).status_code == 303 and _lines(o.id)[0].unit_price == 150
    assert _new(client, [{"product_id": pid, "qty": 1, "unit_price": 100}]).status_code == 409     # not on a new order


def test_a_product_without_a_price_is_sold_at_the_rate_typed():
    pid = _stocked_product("FIX-NONE", 1, 9)
    with _db() as db:
        db.get(Product, pid).price = 0
        db.commit()
    assert _order(_new(_admin(), [{"product_id": pid, "qty": 1, "unit_price": 250}])).total == 250


def test_the_till_and_quotations_refuse_another_rate():
    pid = _stocked_product("FIX-TILL", 1, 9)
    client = _admin()
    with _till_open(1):
        for price, code in ((60, 409), (100, 303)):
            r = client.post("/pos/checkout", follow_redirects=False, data={"cart": json.dumps({
                "items": [{"product_id": pid, "qty": 1, "unit_price": price}], "payments": [{"method": "cash", "amount": price}]})})
            assert r.status_code == code, r.text
    form = {"shop_id": "1", "product_id": [pid], "qty": ["2"], "description": [""], "incl_tax": ["1"]}
    before = _count(Quotation)
    assert client.post("/quotations", data={**form, "price": ["80"]}, follow_redirects=False).status_code == 409
    assert client.post("/quotations", data={**form, "price": ["100"], "discount": ["900"]}, follow_redirects=False).status_code == 409
    assert _count(Quotation) == before                       # nothing half saved
    r = client.post("/quotations", data={**form, "price": ["100"], "discount": ["30"]}, follow_redirects=False)
    qid = int(r.headers["location"].rsplit("/", 1)[1])
    with _db() as db:
        assert db.get(Quotation, qid).total == 170
        # what was quoted holds, also when the price has moved on since
        db.get(Product, pid).price = 130
        db.commit()
    page = client.get(f"/quotations/{qid}").text
    assert 'name="discount"' in page and 'value="30.00"' in page
    assert "Discount" in client.get(f"/quotations/{qid}/print").text
    r = _new(client, [{"product_id": pid, "qty": 2, "unit_price": 100, "discount": 30}], quotation_id=str(qid))
    assert _order(r).total == 170


def _count(model) -> int:
    with _db() as db:
        return len(db.execute(select(model.id)).all())


def test_the_order_screen_shows_the_rate_as_text():
    page = _admin().get("/orders/new").text
    assert "l.fixedRate()" in page and "b-fixed" in page and "Give a discount instead" in page


# --------------------------------------------------- receipt, then a new order
def test_money_on_the_bill_leads_to_the_receipt_and_then_a_new_order():
    pid, cid = _stocked_product("RCPT-NEXT", 1, 9), _customer()
    client = _admin()
    r = _new(client, [{"product_id": pid, "qty": 2, "unit_price": 100}], customer_id=str(cid),
             payments=json.dumps([{"method": "cash", "amount": 50}, {"method": "upi", "amount": 30}]))
    assert r.status_code == 303, r.text
    where = r.headers["location"]
    oid, adv = map(int, re.fullmatch(r"/orders/(\d+)\?receipt=(\d+)", where).groups())
    page = client.get(where).text
    assert "80.00 received" in page and f'href="/advances/{adv}/receipt?next=new"' in page
    # one receipt for both ways of paying, the same from either payment
    with _db() as db:
        both = list(db.execute(select(CustomerAdvance.id).where(CustomerAdvance.order_id == oid)).scalars())
    assert len(both) == 2
    for a in both:
        slip = client.get(f"/advances/{a}/receipt").text
        assert "80.00" in slip and "50.00" in slip and "30.00" in slip and "120.00" in slip and "Paid earlier" not in slip
        assert "window.print(), 250" not in slip            # a reprint stays where it is
    slip = client.get(f"/advances/{adv}/receipt?next=new").text
    assert "afterprint" in slip and f"/orders/new?done={oid}&receipt={adv}" in slip
    new = client.get(f"/orders/new?done={oid}&receipt={adv}").text
    assert "Ready for the next customer" in new and f"/advances/{adv}/receipt?next=new" in new and f'href="/orders/{oid}"' in new
    # money taken later has a receipt of its own
    r = client.post(f"/orders/{oid}/collect", data={"amount": "20", "method": "cash"}, follow_redirects=False)
    later = client.get(f"/advances/{r.headers['location'].split('=')[1]}/receipt").text
    assert "Paid earlier" in later and "80.00" in later and "20.00" in later


def test_an_order_without_money_and_another_shops_order_show_no_receipt():
    pid, cid = _stocked_product("RCPT-NONE", 1, 9), _customer()
    client = _admin()
    r = _new(client, [{"product_id": pid, "qty": 1, "unit_price": 100}], customer_id=str(cid))
    assert re.fullmatch(r"/orders/\d+", r.headers["location"])
    oid = int(r.headers["location"].rsplit("/", 1)[1])
    with _shop_user(2) as other:
        assert "Ready for the next customer" not in other.get(f"/orders/new?done={oid}").text


# ------------------------------------------------------------------------ HSN
def test_hsn_is_on_every_paper_the_customer_gets():
    own, by_cat, cid = _stocked_product("HSN-OWN", 1, 9), _stocked_product("HSN-CAT", 1, 9), _customer()
    with _db() as db:
        db.get(Product, own).hsn_code = "90031900"
        cat = Category(name="HSN test frames", hsn_code="90049090", kind="frame")
        db.add(cat)
        db.flush()
        db.get(Product, by_cat).category_id = cat.id
        db.commit()
    client = _admin()
    r = _new(client, [{"product_id": p, "qty": 1, "unit_price": 100} for p in (own, by_cat)], customer_id=str(cid),
             payments=json.dumps([{"method": "cash", "amount": 200}]))
    oid, adv = map(int, re.fullmatch(r"/orders/(\d+)\?receipt=(\d+)", r.headers["location"]).groups())
    papers = [f"/advances/{adv}/receipt", f"/orders/{oid}/print"]
    with _till_open(1):
        assert client.post(f"/orders/{oid}/deliver", data={f"deliver_{l.id}": "1" for l in _lines(oid)},
                           follow_redirects=False).status_code == 303
    from optiflow.models import Sale
    with _db() as db:
        sale = db.execute(select(Sale.id).where(Sale.order_id == oid)).scalar_one()
    for url in papers + [f"/pos/receipt/{sale}", f"/pos/invoice/{sale}"]:
        text = client.get(url).text
        assert "HSN" in text and "90031900" in text and "90049090" in text, url


# ----------------------------------------------------------------- going back
def test_every_screen_has_a_back_button_and_head_office_tabs_are_steps():
    client = _admin()
    for url in ("/dashboard", "/orders", "/orders/new", "/inventory", "/customers", "/head-office", "/nowhere"):
        assert 'id="backBtn"' in client.get(url, headers={"accept": "text/html"}).text, url
    assert "OF.openTab(id)" in client.get("/head-office").text
    assert "beforeunload" in client.get("/orders/new").text


def test_lens_powers_sit_under_the_order_date_and_a_saved_order_keeps_its_sizes():
    from test_special_orders import _custom
    client = _admin()
    page = client.get("/orders/new").text
    # in the customer area, straight after the dates, with no rate: the bill lines show that
    head = page[page.index('id="ordDate"'):page.index('id="billTbl"')]
    box = head[head.index('id="lensCheck" hidden'):head.index("</table>")]
    assert head.index('id="expDate"') < head.index('id="lensCheck"') < head.index('id="cofBox"')
    assert re.findall(r"<th[^>]*>([^<]+)</th>", box) == ["Lens powers", "SPH", "CYL", "AXIS", "ADD", "Qty"]
    assert "Custom lenses in this order" not in page
    r = _new(client, [_custom()])
    assert r.status_code == 303, r.text
    oid = re.search(r"/orders/(\d+)", r.headers["location"]).group(1)
    page = client.get(f"/orders/{oid}/edit").text
    assert "Test coat" in page and "sizesOf(l) || 'details after saving'" in page


def test_products_can_be_added_to_data_first_made_with_the_customer_app():
    # the app is not in this version, but its data has this column and refuses a product without it
    from optiflow.models import Product
    from optiflow.services import migrations
    assert Product.__table__.c.in_app.default.arg is True
    assert ("products", "in_app", "BOOLEAN", "1") in migrations.ADDITIVE_COLUMNS
