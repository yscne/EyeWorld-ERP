"""Special orders through the real cashier, purchasing and replication services."""
import json

from test_counter_workflows import _admin, _order, _post_order
from test_sync_nodes import _db, shop_computer
from optiflow.models import Category, ChangeLog, Product, SalesOrderLine, StockRequest, StockRequestLine
from optiflow.services import replicate, special_orders
from optiflow.services.tax_categories import Lookup


def _custom(kind="lens", **values):
    with _db() as db:
        cat = db.query(Category).filter_by(kind=kind, active=True).first()
        details = dict(category=cat.id, name="One-off " + kind, **values)
        if kind == "lens":
            details.update(a=52, b=40, dbl=18, ipd=63, rpd=31, lpd=32, rfh=22, lfh=21,
                           frame="Metal", index="1.60", coating="Test coat")
        return dict(special=details, qty=2, unit_price=1050, rx_eye="ou", rx_sph=0)


def test_special_lens_order_and_revision():
    client = _admin()
    row = _custom()
    order = _order(_post_order(client, shop_id="1", lines=json.dumps([row])))
    assert (order.subtotal, order.tax, order.total) == (2000, 100, 2100)
    with _db() as db:
        line = db.query(SalesOrderLine).filter_by(order_id=order.id).one()
        req = db.query(StockRequest).filter_by(order_id=order.id).one()
        p = db.get(Product, line.product_id)
        assert not p.active and p.kind == "lens" and line.incl_tax and line.force_order
        assert line.hsn_code == "9001"
    for path in (f"/orders/{order.id}", "/head-office", f"/purchasing/{req.po_id}"):
        page = client.get(path)
        assert page.status_code == 200 and "LFH 21 mm" in page.text and "Test coat" in page.text
    assert "Test coat" in client.get(f"/orders/{order.id}/edit").text
    row["special"]["original"] = p.id
    row["special"]["coating"] = "Revised coating"
    data = dict(shop_id="1", lines=json.dumps([row]))
    res = client.post(f"/orders/{order.id}/edit", data=data, follow_redirects=False)
    assert res.status_code == 303, res.text
    assert "Revised coating" in client.get(f"/orders/{order.id}").text
    with _db() as db:
        assert db.query(SalesOrderLine).filter_by(order_id=order.id).one().product_id == p.id


def test_incomplete_special_never_silently_drops_from_mixed_order():
    client = _admin()
    for key in ("lfh", "index", "name", "coating", "rx_sph", "unit_price"):
        row = _custom()
        (row if key in row else row["special"]).pop(key)
        response = _post_order(client, shop_id="1", lines=json.dumps([_custom("service"), row]))
        assert response.status_code == 409, key


def test_distinct_items_and_non_stock_service():
    client = _admin()
    rows = [_custom(), _custom(), _custom("frame", colour="black", size="52"),
            _custom("contact_lens", curve=8.6, diameter=14, pack="6 monthly"),
            _custom("solution", pack="120 ml"), _custom("accessory"), _custom("service")]
    order = _order(_post_order(client, shop_id="1", lines=json.dumps(rows)))
    with _db() as db:
        lines = db.query(SalesOrderLine).filter_by(order_id=order.id).all()
        assert len({l.product_id for l in lines}) == len(rows)
        req = db.query(StockRequest).filter_by(order_id=order.id).one()
        requested = db.query(StockRequestLine).filter_by(request_id=req.id).all()
        assert {l.so_line_id for l in requested} == {l.id for l in lines if l.force_order}
        assert len(requested) == len(rows) - 1


def test_branch_one_off_insert_cannot_overwrite_master():
    client = _admin()
    row = _custom()
    with shop_computer(), _db() as db:
        _, p = special_orders.prepare(db, Lookup(db), row, None, False)
        change = db.query(ChangeLog).filter_by(entity="products", row_uuid=p.uuid).one()
        payload = json.loads(change.payload)
        db.rollback()
    with _db() as db:
        change = dict(entity="products", op="insert", payload=payload)
        assert replicate.apply(db, [change], "SH07")["applied"] == 1
        p = db.get(Product, payload["id"])
        assert not p.active
        payload["price"] = 1
        replicate.apply(db, [change], "SH07")
        assert p.price == 1050
        payload["active"] = True
        assert replicate.apply(db, [change], "SH07")["rejected"] == 1
        db.rollback()
