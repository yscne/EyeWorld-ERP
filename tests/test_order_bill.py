"""The sales order bill: GST per line, note and names, PD only in the special
order, and the printed bill with its RE / LE box."""
import json
import re
from types import SimpleNamespace

from sqlalchemy import select

from optiflow.models import (Category, Customer, Prescription, Product, Sale, SaleLine, SalesOrder,
                             SalesOrderLine, Staff)
from optiflow.services import bill_print, orders as order_svc
from optiflow.services.common import eye_label
from test_counter_workflows import _admin, _order, _post_order, _stocked_product
from test_sync_nodes import _db


def _lens_cat():
    with _db() as db:
        return db.execute(select(Category).where(Category.kind == "lens", Category.active, Category.has_power)).scalars().first().id


def _custom(name="Varilux 1.6", **row):
    return {"special": {"category": _lens_cat(), "name": name}, "brand": "Essilor", "qty": 1,
            "unit_price": 1180, "rx_eye": "od", "rx_sph": -1.25, **row}


def _lines(oid):
    with _db() as db:
        return db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == oid).order_by(SalesOrderLine.id)).scalars().all()


def _text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


# --------------------------------------------------------------- GST per line
def test_gst_can_be_set_on_each_line_and_reaches_the_invoice():
    client = _admin()
    pid, other = _stocked_product("GST-LINE", 1, 5), _stocked_product("GST-LINE-2", 1, 5)
    with _db() as db:
        own = db.get(Product, pid).tax_rate
    rows = [{"product_id": pid, "qty": 1, "unit_price": 1050, "tax_rate": 0.05},
            {"product_id": other, "qty": 1, "unit_price": 1120, "tax_rate": 0.12},
            _custom(tax_rate=0.18), _custom("Plain lens")]
    o = _order(_post_order(client, shop_id="1", lines=json.dumps(rows)))
    got = _lines(o.id)
    assert [l.tax_rate for l in got[:3]] == [0.05, 0.12, 0.18]
    assert o.total == 1050 + 1120 + 1180 * 2                    # GST is inside the rate
    with _db() as db:
        assert db.get(Product, pid).tax_rate == own             # the product keeps its own rate
        typed, plain = db.get(Product, got[2].product_id), db.get(Product, got[3].product_id)
        cat = db.get(Category, _lens_cat())
        assert typed.tax_rate == 0.18 and plain.tax_rate_id == cat.tax_rate_id
        assert typed.tax_rate == plain.tax_rate or typed.tax_rate_id is None
    client.post(f"/orders/{o.id}/deliver", data={f"deliver_{got[1].id}": "1"})
    with _db() as db:
        sale = db.execute(select(Sale).where(Sale.order_id == o.id)).scalar_one()
        assert db.execute(select(SaleLine.tax_rate).where(SaleLine.sale_id == sale.id)).scalar_one() == 0.12
        assert (sale.total, sale.tax) == (1120, 120)


def test_a_gst_outside_0_to_100_is_refused():
    client = _admin()
    pid = _stocked_product("GST-BAD", 1, 5)
    for row in ({"product_id": pid, "qty": 1, "unit_price": 100, "tax_rate": 1.8},
                {"product_id": pid, "qty": 1, "unit_price": 100, "tax_rate": -0.05}, _custom(tax_rate=18)):
        r = _post_order(client, shop_id="1", lines=json.dumps([row]))
        assert r.status_code == 409 and "between 0 and 100" in r.text


# ------------------------------------------------------- note and the names
def test_note_salesman_and_billed_by_are_kept_printed_and_split():
    client = _admin()
    with _db() as db:
        db.add(Staff(name="Noufal Bill", role="sales", shop_id=1))
        db.commit()
        sid = db.execute(select(Staff.id).where(Staff.name == "Noufal Bill")).scalar_one()
    page = client.get("/orders/new").text
    assert '<option value="Noufal Bill">' in page and re.search(r'name="billed_by"[^>]*value="[^"]+"', page)
    a, b = _stocked_product("NOTE-A", 1, 3), _stocked_product("NOTE-B", 1, 3)
    lines = json.dumps([{"product_id": p, "qty": 1, "unit_price": 100} for p in (a, b)])
    form = dict(shop_id="1", lines=lines, seller_name="  noufal   bill ", billed_by="Asha", remarks="Call before 5\nGift wrap")
    o = _order(_post_order(client, **form))
    assert (o.seller_id, o.seller_name, o.billed_by, o.remarks) == (sid, "noufal bill", "Asha", "Call before 5\nGift wrap")
    for path in (f"/orders/{o.id}", f"/orders/{o.id}/print", f"/orders/{o.id}/edit"):
        text = client.get(path).text
        assert "noufal bill" in text and "Asha" in text and "Gift wrap" in text, path
    # someone not on the staff list: the name alone; the order opens again with what was saved
    r = client.post(f"/orders/{o.id}/edit", follow_redirects=False, data={**form, "seller_name": "Guest Seller"})
    assert r.status_code == 303, r.text
    with _db() as db:
        o = db.get(SalesOrder, o.id)
        assert (o.seller_id, o.seller_name, o.billed_by) == (None, "Guest Seller", "Asha")
        new = order_svc.split_order(db, o, {_lines(o.id)[1].id: 1})
        assert (new.seller_name, new.billed_by, new.remarks) == ("Guest Seller", "Asha", o.remarks)
        assert new.note == f"Split from {o.number}"             # the system's own note is untouched
        db.commit()
    line = _lines(o.id)[0]
    client.post(f"/orders/{o.id}/deliver", data={f"deliver_{line.id}": "1"})
    with _db() as db:
        sale = db.execute(select(Sale.id).where(Sale.order_id == o.id)).scalar_one()
    for path in (f"/pos/invoice/{sale}", f"/pos/receipt/{sale}"):
        text = client.get(path).text
        assert "Guest Seller" in text and "Asha" in text, path


# ------------------------------------------------------------------------ PD
def _rx_customer(pd=63):
    with _db() as db:
        c = Customer(name="Pd Person", phone="9000088001")
        db.add(c)
        db.flush()
        rx = Prescription(customer_id=c.id, right_sphere=-2.0, right_cylinder=-0.5, right_axis=175, right_add=1.5,
                          left_sphere=-1.75, pd=pd)
        db.add(rx)
        db.commit()
        return c.id, rx.id


def test_pd_is_only_in_the_special_order():
    client = _admin()
    page = client.get("/orders/new").text
    assert 'data-k="pd"' not in page and ">PD</th>" not in page
    cid, rx = _rx_customer()
    o = _order(_post_order(client, shop_id="1", customer_id=str(cid), prescription_id=str(rx), lines=json.dumps([_custom()])))
    (line,) = _lines(o.id)
    assert line.rx_pd == ""
    page = client.get(f"/orders/{o.id}?details=1").text
    assert re.search(r'name="ipd" value="63"', page) and "details to come" in page      # offered, not yet saved
    # a PD saved on an earlier order stays when the order is edited
    assert '"rx_pd": "61"' in _edit_page_with_pd(client, o.id, "61")


def _edit_page_with_pd(client, oid, pd):
    with _db() as db:
        db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == oid)).scalars().one().rx_pd = pd
        db.commit()
    return client.get(f"/orders/{oid}/edit").text


# ------------------------------------------------------------- printed bill
def _l(eye, sph=None, cyl=None, axis=None, add=None):
    return SimpleNamespace(rx_eye=eye, rx_sph=sph, rx_cyl=cyl, rx_axis=axis, rx_add=add)


def test_rx_box_distance_and_near():
    (b,) = bill_print.rx_boxes([_l("od", -1.25, -0.5, 90, 2), _l("os", 0)])
    assert b["re"] == {"dv": ["-1.25", "-0.50", "90"], "nv": ["+0.75", "-0.50", "90"]}
    assert b["le"] == {"dv": ["+0.00", "", ""], "nv": ["", "", ""]} and b["lines"] == [1, 2]
    (b,) = bill_print.rx_boxes([_l("", None), _l("ou", -3.25), _l("ou", -3.25)])   # frame, two packs of one power
    assert b["re"] == b["le"] and b["re"]["dv"][0] == "-3.25" and b["lines"] == [2, 3]
    (b,) = bill_print.rx_boxes([_l("os", 1)])
    assert b["re"] is None and b["le"]["dv"][0] == "+1.00"
    two = bill_print.rx_boxes([_l("od", -1), _l("os", -1), _l("od", 2), _l("os", 2.5)])
    assert [x["lines"] for x in two] == [[1, 2], [3, 4]]
    assert bill_print.rx_boxes([_l("")]) == []


def test_order_prints_two_copies_with_gst_money_and_powers():
    client = _admin()
    cid, rx = _rx_customer()
    pid = _stocked_product("PRINT-F", 1, 5)
    rows = [{"product_id": pid, "qty": 2, "unit_price": 525, "tax_rate": 0.05, "discount": 50}, _custom(tax_rate=0.18, rx_add=2)]
    o = _order(_post_order(client, shop_id="1", customer_id=str(cid), prescription_id=str(rx), lines=json.dumps(rows),
                           payments=json.dumps([{"method": "cash", "amount": 500}])))
    html = client.get(f"/orders/{o.id}/print").text
    assert "@page { size: A5 portrait;" in html
    sheets = html.split('<section class="wo-sheet"')[1:]
    assert len(sheets) == 2 and "WORK ORDER CUSTOMER" in sheets[0] and "WORK ORDER CUSTOMER" not in sheets[1]
    code = _lines(o.id)[1].barcode
    for s in map(_text, sheets):
        assert code and code in s
        assert "Total : 2230.00 Discount : 50.00" in s and f"Grand Total : {o.total:.2f}" in s
        assert "Advance : 500.00 Balance : 1680.00" in s
        cg, sg = (float(re.search(k + r" : ([\d.]+)", s).group(1)) for k in ("CGST", "SGST"))
        assert round(cg + sg, 2) == o.tax
        assert "RE SPH CYL AXIS DV -1.25 NV +0.75 LE SPH CYL AXIS DV NV" in s
    assert "Varilux 1.6" in sheets[1] and "Varilux 1.6" not in sheets[0]      # short name for the customer


def test_print_takes_the_prescription_when_the_lines_have_no_power():
    client = _admin()
    cid, rx = _rx_customer()
    pid = _stocked_product("PRINT-RX", 1, 5)
    o = _order(_post_order(client, shop_id="1", customer_id=str(cid), prescription_id=str(rx),
                           lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 100}])))
    s = _text(client.get(f"/orders/{o.id}/print").text)
    assert "RE SPH CYL AXIS DV -2.00 -0.50 175 NV -0.50 -0.50 175 LE SPH CYL AXIS DV -1.75 NV" in s and "PD : 63" in s


def test_tax_invoice_keeps_its_gst_parts():
    client = _admin()
    o = _order(_post_order(client, shop_id="1", lines=json.dumps([_custom(tax_rate=0.18, rx_eye="ou")])))
    (line,) = _lines(o.id)
    client.post(f"/orders/{o.id}/deliver", data={f"deliver_{line.id}": "1"})
    with _db() as db:
        sale = db.execute(select(Sale).where(Sale.order_id == o.id)).scalar_one()
    html = client.get(f"/pos/invoice/{sale.id}").text
    assert "@page { size: A5 portrait;" in html
    s = _text(html)
    for bit in ("Place of supply :", "HSN / SAC", "CGST", "Total tax", "Authorised signatory", sale.number, line.barcode,
                "Taxable value : 1000.00", "RE SPH CYL AXIS DV -1.25", "LE SPH CYL AXIS DV -1.25"):
        assert bit in s, bit


# ---------------------------------------------------------------- eye labels
def test_eyes_read_re_le_be():
    assert [eye_label(x) for x in ("od", "os", "ou", "R", "L", "Both", "", None)] == ["RE", "LE", "BE", "RE", "LE", "BE", "", ""]
    client = _admin()
    page = client.get("/orders/new").text
    assert '<option value="ou">BE</option>' in page and "Both" not in page[page.index("editCells"):page.index("rowNode")]
    o = _order(_post_order(client, shop_id="1", lines=json.dumps([_custom(rx_eye="ou")])))
    for path in (f"/orders/{o.id}", "/head-office"):
        assert "BE" in client.get(path).text
    assert "Both eyes" not in client.get(f"/orders/{o.id}").text
