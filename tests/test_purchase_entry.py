"""Purchasing, label selection and non-posting rack checks."""
import json
import re

from sqlalchemy import select

from optiflow.models import (Category, POLine, Product, PurchaseInvoice, PurchaseInvoiceLine,
                             PurchaseOrder, PurchaseRackCount)
from optiflow.services import racks
from optiflow.services.common import stock_on_hand
from test_counter_workflows import _admin
from test_head_office import _head_office
from test_ho_supply_flow import _db, _sup


def _line(name, kind="frame", **extras):
    with _db() as db:
        cat = db.scalar(select(Category).where(Category.kind == kind, Category.active).order_by(Category.sort))
        return dict(name=name, category_id=cat.id, qty=50, unit_cost=110, sales_rate=399, **extras)


def _post(c, prefix, lines, url="/purchasing/new", **extra):
    return c.post(url, data=dict(shop_id=1, supplier_id=_sup(), prefix=prefix,
                                 lines=json.dumps(lines), **extra), follow_redirects=False)


def _po(c, prefix, lines):
    r = _post(c, prefix, lines)
    assert r.status_code == 303, r.text
    with _db() as db:
        return db.get(PurchaseOrder, int(r.headers["location"].split("/")[-1]))


def test_purchase_series_and_product_creation():
    c = _admin()
    for path in ("/purchasing/new", "/purchasing/invoices/new", "/head-office/buy"):
        page = c.get(path)
        assert page.status_code == 200 and 'id="purchaseNumber"' in page.text and 'id="buyTemplate"' in page.text
    row = _line("Crystal Blue", brand="QA Frames", barcode="QA662800", colour="Blue")
    assert _post(c, "BAD1", [row]).status_code == 400
    with _db() as db:
        assert not db.scalar(select(Product).where(Product.barcode == row["barcode"]))
    po = _po(c, "qbuy", [row])
    assert po.number == "QBUY-000000"
    with _db() as db:
        p = db.scalar(select(Product).where(Product.barcode == row["barcode"]))
        assert p.item_no and p.brand.name == "QA Frames" and p.colour == "Blue"
        assert p.hsn_code == "9003" and p.tax_rate == 0.05 and stock_on_hand(db, p.id, 1) == 0
    assert c.get("/purchasing/next-number?prefix=qbuy").json()["number"] == "QBUY-000001"
    assert _po(c, "QBUY", [dict(product_id=p.id, qty=1, unit_cost=90)]).number == "QBUY-000001"
    assert _post(c, "QBUY", [row]).status_code == 400


def test_ho_purchase_for_a_branch_and_bill_hsn():
    c = _head_office()
    row = _line("QA plano", "lens", rx_eye="L", rx_sph=0, rx_axis=90)
    r = _post(c, "QLAB", [row], "/head-office/buy", for_shop="1")
    assert r.status_code == 303, r.text
    with _db() as db:
        po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.number == "QLAB-000000"))
        line = db.scalar(select(POLine).where(POLine.po_id == po.id))
        assert json.loads(line.details)["rx_sph"] == 0
        p = db.get(Product, line.product_id)
        p.hsn_code = ""
        db.commit()
    c = _admin()
    row.update(product_id=p.id, cost_includes_tax=True)
    resp = _post(c, "QBILL", [row], "/purchasing/invoices/new", supplier_inv_no="QA-339", po_id=po.id)
    assert resp.status_code == 303, resp.text
    with _db() as db:
        inv = db.scalar(select(PurchaseInvoice).where(PurchaseInvoice.number == "QBILL-000000"))
        item = db.scalar(select(PurchaseInvoiceLine).where(PurchaseInvoiceLine.invoice_id == inv.id))
        assert item.hsn_code == "9001" and item.rx_sph == 0
        assert inv.total == po.total == 5500 and inv.match_status == "matched"
    page = c.get(resp.headers["location"] + "/print")
    assert "9001" in page.text and po.number in page.text and inv.number in page.text


def test_rack_reconciliation_and_label_copies_are_scoped_to_the_order():
    c = _admin()
    row = _line("Rack test frame")
    po = _po(c, "QRACK", [row, row])
    with _db() as db:
        pid = db.scalar(select(POLine.product_id).where(POLine.po_id == po.id))
    for shop in (1, 2):
        page = c.get(f"/inventory/labels?shop={shop}&source=po&po={po.number.lower()}")
        items = json.loads(re.search(r"const ROWS = (.*);", page.text).group(1))
        assert [(x["id"], x["copies"]) for x in items] == ([(pid, 100)] if shop == 1 else [])
    url = f"/inventory/verify?shop=1&po={po.number}&rack=A"
    text = c.get(url).text
    assert "sessionStorage" not in text.split('id="saveForm"')[-1].split("</script>")[0]
    assert 'id="resetBtn"' in text and 'id="scanMode"' in text
    with _db() as db:
        assert not db.scalar(select(PurchaseRackCount).where(PurchaseRackCount.po_id == po.id))
    def save(rack, qty):
        return c.post("/inventory/verify", data=dict(shop_id=1, po=po.number, rack=rack, finish=1,
                      lines=json.dumps([dict(id=pid, qty=qty)])), follow_redirects=False)
    assert "error=" in save("A", -1).headers["location"]
    for rack, qty in [("A", 45), ("B", 50), ("A", 50)]:
        assert "saved=1" in save(rack, qty).headers["location"]
    page = c.get(url).text
    line = json.loads(re.search(r"^(\[.*\])\.forEach\(add\)", page, re.M).group(1))[0]
    assert (line["system_qty"], line["other"], line["counted_qty"]) == (100, 50, 50)
    with _db() as db:
        assert stock_on_hand(db, pid, 1) == 0 and pid not in racks.racks_of(db, 1)


def test_shelf_assignment_and_count_save_together():
    c = _admin()
    po = _po(c, "QMOVE", [_line("Move with count")])
    with _db() as db:
        pid = db.scalar(select(POLine.product_id).where(POLine.po_id == po.id))
    for qty in (-1, 2):
        c.post("/inventory/verify", data=dict(shop_id=1, rack="Test55",
               lines=json.dumps([dict(id=pid, move=True, from_rack="", qty=qty, shown=0)])))
        with _db() as db:
            assert racks.racks_of(db, 1).get(pid) == (None if qty < 0 else "TEST55")
