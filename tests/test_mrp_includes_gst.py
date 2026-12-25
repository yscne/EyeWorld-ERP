"""The rate is the MRP: the customer pays exactly that, GST is inside it. What
was saved before that rule keeps GST on top, whatever happens to it next."""
from __future__ import annotations

import json
import re

from sqlalchemy import select

from test_backorder_pricing import _lens
from test_counter_workflows import _admin, _order, _own_prices, _post_order, _sale, _sell, _till_open

from optiflow.db import get_sessionmaker
from optiflow.models import Account, JournalEntry, JournalLine, Quotation, QuotationLine, Sale, SaleLine, SalesOrder, SalesOrderLine
from optiflow.services.india import hsn_summary


def _db():
    return get_sessionmaker("main")()


def _lines(db, oid):
    return db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == oid)).scalars().all()


def _new_order(client, pid, qty=2, price=1000):
    return _order(_post_order(client, shop_id="1", lines=json.dumps(
        [{"product_id": pid, "qty": qty, "unit_price": price}])))


def _make_old(oid):
    """As an order saved before the rule: GST on top."""
    with _db() as db:
        order = db.get(SalesOrder, oid)
        (ln,) = _lines(db, oid)
        ln.incl_tax = False
        order.subtotal = ln.qty * ln.unit_price
        order.tax = round(order.subtotal * ln.tax_rate, 2)
        ln.line_total = order.total = order.subtotal + order.tax
        db.commit()


def _deliver(client, oid, qty):
    with _db() as db:
        (ln,) = _lines(db, oid)
    r = client.post(f"/orders/{oid}/deliver", data={f"deliver_{ln.id}": str(qty)}, follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        return db.execute(select(Sale).where(Sale.order_id == oid).order_by(Sale.id.desc())).scalars().first()


def test_a_new_order_costs_the_mrp_up_to_the_bill_and_the_books():
    client = _admin()
    o = _new_order(client, _lens("MRP-NEW", 1, 5))
    assert (o.subtotal, o.tax, o.total) == (1904.76, 95.24, 2000)
    with _till_open(1):
        sale = _deliver(client, o.id, 2)
    assert (sale.subtotal, sale.tax, sale.total) == (1904.76, 95.24, 2000)
    with _db() as db:
        je = db.execute(select(JournalEntry.id).where(JournalEntry.ref_type == "sale", JournalEntry.ref_id == sale.id))
        rows = {}
        for jl in db.execute(select(JournalLine).where(JournalLine.entry_id.in_(je.scalars().all()))).scalars():
            code = db.get(Account, jl.account_id).code
            rows[code] = round(rows.get(code, 0) + jl.debit - jl.credit, 2)
        assert rows["4000"] == -1904.76 and abs(sum(rows.values())) < 0.01
        lines = db.execute(select(SaleLine).where(SaleLine.sale_id == sale.id)).scalars().all()
        (h,) = hsn_summary(lines, True)
        assert (h["taxable"], h["tax"]) == (1904.76, 95.24)
    bill = re.sub(r"<[^>]+>|\s+", " ", client.get(f"/pos/invoice/{sale.id}").text)
    assert "Rates are MRP and include GST" in bill and re.search(r"Discount : +0\.00", bill)


def test_an_order_saved_with_gst_on_top_keeps_its_amounts():
    client = _admin()
    o = _new_order(client, _lens("MRP-OLD", 1, 5))
    _make_old(o.id)
    page = client.get(f"/orders/{o.id}/edit").text
    assert '"incl_tax": false' in page
    # saved again unchanged, as the form sends it
    with _db() as db:
        (ln,) = _lines(db, o.id)
    r = client.post(f"/orders/{o.id}/edit", follow_redirects=False, data={"shop_id": "1", "lines": json.dumps(
        [{"product_id": ln.product_id, "qty": 2, "unit_price": 1000, "tax_rate": 0.05, "incl_tax": False}])})
    assert r.status_code == 303, r.text
    with _db() as db:
        assert db.get(SalesOrder, o.id).total == 2100
    with _till_open(1):
        assert _deliver(client, o.id, 1).total == 1050           # a part delivery too
        sale = _deliver(client, o.id, 1)
        assert sale.total == 1050
        assert client.post(f"/pos/refund/{sale.id}", follow_redirects=False).status_code == 303
    with _db() as db:
        assert db.execute(select(Sale).where(Sale.ref_sale_id == sale.id)).scalar_one().total == 1050
    assert "Rates are MRP" not in client.get(f"/pos/receipt/{sale.id}").text


def test_the_till_and_quotations_charge_the_mrp():
    client = _admin()
    pid = _lens("MRP-TILL", 1, 5)
    sale = _sale(_sell(client, pid, qty=1))
    assert sale.total == 100 and sale.tax == 4.76
    _own_prices([{"product_id": pid, "unit_price": 1000}])
    r = client.post("/quotations", follow_redirects=False, data={
        "shop_id": "1", "product_id": [pid], "qty": ["1"], "price": ["1000"], "description": [""], "incl_tax": ["1"]})
    qid = int(r.headers["location"].rsplit("/", 1)[1])
    with _db() as db:
        q = db.get(Quotation, qid)
        assert (q.subtotal, q.tax, q.total) == (952.38, 47.62, 1000)
    r = client.post(f"/orders/convert/{qid}", follow_redirects=False)
    assert _order(r).total == 1000


def test_an_old_quotation_still_converts_at_the_quoted_total():
    client = _admin()
    pid = _lens("MRP-QUOTE", 1, 5)
    with _db() as db:
        q = Quotation(shop_id=1, number="QT-OLD-1", subtotal=1000, tax=50, total=1050)
        db.add(q)
        db.flush()
        db.add(QuotationLine(quotation_id=q.id, product_id=pid, description="x", qty=1, price=1000, tax_rate=0.05))
        db.commit()
        qid = q.id
    assert 'name="incl_tax" value="0"' in client.get(f"/quotations/{qid}").text
    assert _order(client.post(f"/orders/convert/{qid}", follow_redirects=False)).total == 1050
