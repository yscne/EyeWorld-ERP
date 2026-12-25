"""Special orders through the real cashier, purchasing and replication services."""
import json

from test_counter_workflows import _admin, _order, _post_order, _till_open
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
    # what billing needs: the particulars, the power of a lens, the rate
    for key in ("name", "rx_sph", "unit_price"):
        row = _custom()
        (row if key in row else row["special"]).pop(key)
        response = _post_order(client, shop_id="1", lines=json.dumps([_custom("service"), row]))
        assert response.status_code == 409, key
    # the rest can follow after billing: the bill is saved and opens on the details
    row = _custom()
    for key in ("lfh", "index", "coating"):
        row["special"].pop(key)
    response = _post_order(client, shop_id="1", lines=json.dumps([_custom("service"), row]))
    assert response.status_code == 303 and response.headers["location"].endswith("?details=1#special")


def _bill_lens(client, **extra):
    """A custom lens billed with only its brand, particulars and power."""
    with _db() as db:
        cat = db.query(Category).filter_by(kind="lens", active=True).first()
    row = dict(special=dict(category=cat.id, name="Varilux 1.6 progressive"), brand="Essilor",
               qty=1, unit_price=4500, rx_eye="od", rx_sph=-1.25, rx_add=2, **extra)
    r = _post_order(client, shop_id="1", lines=json.dumps([row]))
    assert r.status_code == 303, r.text
    assert r.headers["location"].endswith("?details=1#special")
    return _order(r)


def test_lens_billed_now_details_after_and_head_office_waits_for_them():
    from sqlalchemy import select
    from test_barcodes import _supplier
    from test_head_office import _head_office, _requests
    from optiflow.models import LensCode, PurchaseOrder, StockRequestLine
    client = _admin()
    order = _bill_lens(client)
    with _db() as db:
        line = db.query(SalesOrderLine).filter_by(order_id=order.id).one()
        assert line.brand == "Essilor" and special_orders.incomplete(line.special_details)
        code = db.execute(select(LensCode.code).where(LensCode.so_line_id == line.id)).scalar()
        assert line.barcode == code and code.startswith("01")
    page = client.get(f"/orders/{order.id}?details=1").text
    assert "Special order details needed" in page and f"/orders/{order.id}/lines/{line.id}/special" in page
    assert "details to fill" in client.get("/orders").text
    # head office sees it is waiting and cannot send it to a supplier yet
    ho = _head_office()
    (req,) = _requests(order.id)
    assert "details to come" in ho.get("/head-office").text
    with _db() as db:
        rls = db.query(StockRequestLine).filter_by(request_id=req.id).all()
    send = {"supplier_id": str(_supplier()), **{f"cost_{ln.id}": "900" for ln in rls}}
    r = ho.post(f"/head-office/requests/{req.id}/order", data=send, follow_redirects=False)
    assert r.status_code == 409 and "still to be filled" in r.text
    # the shop fills them: every field is needed now
    url = f"/orders/{order.id}/lines/{line.id}/special"
    full = dict(brand="Essilor", index="1.60", coating="Crizal", frame="Metal",
                a="52", b="40", dbl="18", ipd="63", rpd="31", lpd="32", rfh="22", lfh="21")
    assert client.post(url, data={**full, "coating": ""}).status_code == 409
    assert client.post(url, data={**full, "a": "-1"}).status_code == 409
    r = client.post(url, data=full, follow_redirects=False)
    assert r.status_code == 303 and "details=1" not in r.headers["location"]
    with _db() as db:
        line = db.get(SalesOrderLine, line.id)
        assert not special_orders.incomplete(line.special_details) and line.rx_pd == "63"
    assert "details to fill" not in client.get("/orders").text.split(order.number, 1)[1].split("</tr>")[0]
    assert "Crizal" in ho.get("/head-office").text
    assert ho.post(f"/head-office/requests/{req.id}/order", data=send, follow_redirects=False).status_code == 303
    with _db() as db:
        po = db.get(PurchaseOrder, db.get(StockRequest, req.id).po_id)
        assert po.status == "submitted"
    # ordered: the details are fixed
    assert client.post(url, data={**full, "coating": "Other"}).status_code == 409
    assert "can no longer change" in client.get(f"/orders/{order.id}").text
    assert code in client.get(f"/purchasing/{po.id}").text


@_till_open(1)
def test_split_payment_on_the_bill_books_each_method():
    from optiflow.models import CustomerAdvance
    client = _admin()
    pays = [{"method": "cash", "amount": 1000}, {"method": "upi", "amount": 500}]
    r = _post_order(client, shop_id="1", customer_name="Split Payer", customer_phone="9000044411",
                    lines=json.dumps([_custom("service")]), payments=json.dumps(pays))
    order = _order(r)
    with _db() as db:
        got = sorted((a.method, a.amount) for a in db.query(CustomerAdvance).filter_by(order_id=order.id))
    assert got == [("cash", 1000), ("upi", 500)]
    # more than the bill, or with no customer, is refused and nothing is saved
    too_much = json.dumps([{"method": "cash", "amount": 999999}])
    assert _post_order(client, shop_id="1", customer_name="Over Payer", customer_phone="9000044412",
                       lines=json.dumps([_custom("service")]), payments=too_much).status_code == 409
    assert _post_order(client, shop_id="1", lines=json.dumps([_custom("service")]),
                       payments=json.dumps(pays)).status_code == 409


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


def test_the_second_lens_offers_the_frame_sizes_of_the_first():
    client = _admin()
    with _db() as db:
        cat = db.query(Category).filter_by(kind="lens", active=True).first().id
    rows = [dict(special=dict(category=cat, name="Pair 1.6"), brand="Essilor", qty=1, unit_price=900,
                 rx_eye=eye, rx_sph=-1) for eye in ("od", "os")]
    order = _order(_post_order(client, shop_id="1", lines=json.dumps(rows)))
    page = client.get(f"/orders/{order.id}?details=1").text
    # offered on the second lens only; the first empty box of the first lens has the cursor
    assert page.count("data-same hidden></button>") == 1 and page.count(" data-first>") == 1
    assert page.index(" data-first>") < page.index("data-same hidden>")
    assert "data-first" not in client.get(f"/orders/{order.id}").text.split("<script>")[0]
