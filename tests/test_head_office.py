"""Head office stock requests, and customers with several patients on one phone."""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from test_counter_workflows import _admin, _order, _post_order, _stocked_product, app

from optiflow import auth
from optiflow.db import get_sessionmaker
from optiflow.models import (Customer, Patient, Product, SalesOrder, Shop, StockMove,
                             StockRequest, StockRequestLine, Transfer, User)
from optiflow.services.common import stock_on_hand



def _head_office() -> TestClient:
    """Signed in as the head office person: role head_office, no shop."""
    with get_sessionmaker("main")() as db:
        u = db.execute(select(User).where(User.username == "hoffice")).scalar_one_or_none()
        if not u:
            u = User(username="hoffice", full_name="Head Office", role="head_office",
                     password_hash="x", active=True, must_change_password=False)
            db.add(u)
            db.commit()
        token = auth.store.create(u)
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, token)
    return client


@contextmanager
def _shop_user(shop_id: int):
    with get_sessionmaker("main")() as db:
        u = db.execute(select(User).where(User.username == "manager")).scalar_one()
        u.shop_id, u.must_change_password = shop_id, False
        db.commit()
        token = auth.store.create(u)
        uid = u.id
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, token)
    try:
        yield client
    finally:
        with get_sessionmaker("main")() as db:
            db.get(User, uid).shop_id = None
            db.commit()


def _requests(order_id: int) -> list[StockRequest]:
    with get_sessionmaker("main")() as db:
        return list(db.execute(select(StockRequest).where(StockRequest.order_id == order_id)).scalars())


def _req_lines(rid: int) -> list[tuple[int, float]]:
    with get_sessionmaker("main")() as db:
        return [(ln.product_id, ln.qty) for ln in db.execute(
            select(StockRequestLine).where(StockRequestLine.request_id == rid)).scalars()]


# --------------------------------------------------------------- customers
def test_new_customer_is_added_from_the_order_screen_with_its_patients():
    client = _admin()
    r = client.post("/api/customers/quick", data={
        "phone": "97470 55501", "name": "Rahul Menon", "birth_date": "1980-03-15",
        "gender": "m", "place": "Kochi"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert (c["name"], c["phone"]) == ("Rahul Menon", "9747055501")
    holder = c["patients"][0]
    assert holder["relation"] == "self" and holder["id"] and holder["age"] >= 40
    # the same number cannot make a second account
    dup = client.post("/api/customers/quick", data={"phone": "+97470-55501", "name": "Someone"})
    assert dup.status_code == 409 and "Rahul Menon" in dup.json()["detail"]
    assert client.post("/api/customers/quick", data={"phone": "12", "name": "X"}).status_code == 409
    future = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    assert client.post("/api/customers/quick", data={
        "phone": "9747055599", "name": "Later", "birth_date": future, "gender": "m", "place": "Kochi"}).status_code == 409
    # a new patient needs a date of birth, gender and place
    missing = client.post("/api/customers/quick", data={"phone": "9747055598", "name": "No Details"})
    assert missing.status_code == 409 and "date of birth, gender and place" in missing.json()["detail"]

    kid = client.post(f"/api/customers/{c['id']}/patients", data={
        "name": "Anvi Rahul", "relation": "child", "birth_date": "2018-06-01", "gender": "f"}).json()
    assert kid["relation"] == "child" and 5 <= kid["age"] <= 12
    listed = client.get(f"/api/customers/{c['id']}/patients").json()["patients"]
    assert [p["name"] for p in listed] == ["Rahul Menon", "Anvi Rahul"]

    o = _order(_post_order(client, customer_id=str(c["id"]), patient_id=str(kid["id"]),
                           order_date="2026-11-30"))
    assert o.patient_id == kid["id"] and o.order_date == datetime(2026, 11, 30)
    page = client.get(f"/orders/{o.id}").text
    assert "Anvi Rahul" in page and "9747055501" in page

    # someone else's patient, or a future order date, is refused
    other = _order(_post_order(client, customer_name="Other Person", customer_phone="9747055502"))
    assert _post_order(client, customer_id=str(other.customer_id),
                       patient_id=str(kid["id"])).status_code == 409
    assert _post_order(client, customer_id=str(c["id"]), order_date=future).status_code == 409


def test_typed_new_customer_gets_the_account_holder_as_patient():
    client = _admin()
    o = _order(_post_order(client, customer_name="Meera Pillai", customer_phone="9747055503",
                           patient_id="0"))
    with get_sessionmaker("main")() as db:
        p = db.get(Patient, o.patient_id)
        assert (p.customer_id, p.name, p.relation) == (o.customer_id, "Meera Pillai", "self")
    assert _order(_post_order(client, customer_id="0")).patient_id is None


def test_order_form_shows_number_date_and_patient_but_no_order_discount():
    from optiflow.services.orders import next_order_number
    page = _admin().get("/orders/new").text
    with get_sessionmaker("main")() as db:
        nxt = next_order_number(db, 1)
    assert f'id="orderNo" title="The number this order gets when you create it">{nxt}<' in page
    assert 'name="order_date"' in page and 'name="patient_id"' in page
    assert ">Account name<" in page and ">Age<" in page
    assert 'name="discount"' not in page and 'name="note"' not in page
    assert 'id="newPopBtn"' in page and 'name="customer_place"' in page


def test_place_typed_on_the_order_is_kept_on_the_customer():
    client = _admin()
    o = _order(_post_order(client, customer_name="Anil Varghese", customer_phone="9747055506",
                           customer_place="Kottayam"))
    with get_sessionmaker("main")() as db:
        assert db.get(Customer, o.customer_id).place == "Kottayam"
    # an existing customer picked on the order: a new place replaces the old, blank keeps it
    _order(_post_order(client, customer_id=str(o.customer_id), customer_place="Pala"))
    _order(_post_order(client, customer_id=str(o.customer_id), customer_place=""))
    with get_sessionmaker("main")() as db:
        assert db.get(Customer, o.customer_id).place == "Pala"


def test_prescription_can_belong_to_a_patient():
    client = _admin()
    c = client.post("/api/customers/quick", data={"phone": "9747055504", "name": "Joseph K", "birth_date": "1985-05-05", "gender": "m", "place": "Kochi"}).json()
    dad = client.post(f"/api/customers/{c['id']}/patients", data={
        "name": "Kurian K", "relation": "parent", "birth_date": "1950-01-01", "gender": "m"}).json()
    r = client.post(f"/customers/{c['id']}/prescription", data={
        "patient_id": str(dad["id"]), "right_sphere": "1.5", "left_sphere": "1.75"},
        follow_redirects=False)
    assert r.status_code == 303
    rx = client.get(f"/api/customers/{c['id']}/prescriptions").json()
    assert rx[0]["patient_id"] == dad["id"]
    page = client.get(f"/customers/{c['id']}").text
    assert "Patients on this account" in page and "Kurian K" in page


# ------------------------------------------------------------- head office
def test_head_office_is_a_person_who_sends_from_another_shop():
    pid = _stocked_product("HO-FRAME", 3, 10)
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps(
            [{"product_id": pid, "qty": 2, "unit_price": 100}])))
        reqs = _requests(o.id)
        assert len(reqs) == 1 and reqs[0].status == "pending" and reqs[0].shop_id == 1
        assert _req_lines(reqs[0].id) == [(pid, 2.0)]
        rid = reqs[0].id
        # asking again adds nothing: the shortage is already requested
        assert shop.post(f"/orders/{o.id}/request-stock", follow_redirects=False).status_code == 409

        page = ho.get("/head-office").text
        assert reqs[0].number in page and o.number in page
        # a branch manager is not the head office
        assert shop.get("/head-office").status_code == 403
        assert shop.post(f"/head-office/requests/{rid}/send", data={"from_shop": "3"}).status_code == 403

        # not enough at shop 2: refused; from shop 3: sent as a transfer
        r = ho.post(f"/head-office/requests/{rid}/send", data={"from_shop": "2"})
        assert r.status_code == 409 and "free to send" in r.text
        r = ho.post(f"/head-office/requests/{rid}/send", data={"from_shop": "3", "reply": "On today's van"},
                    follow_redirects=False)
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            req = db.get(StockRequest, rid)
            tr = db.get(Transfer, req.transfer_id)
            assert (req.status, req.from_shop, req.reply) == ("sent", 3, "On today's van")
            assert (tr.from_shop, tr.to_shop, tr.status) == (3, 1, "in_transit")
        assert ho.post(f"/head-office/requests/{rid}/send", data={"from_shop": "3"}).status_code == 409

        # the 2 on the way are promised: shop 3 can move only 8 more
        r = ho.post("/transfers/new", data={"from_shop": "3", "to_shop": "2",
                                            "lines": json.dumps([{"product_id": pid, "qty": 9}])})
        assert r.status_code == 400 and "only 8 of" in r.text

        # the shop receives it from its own requests page
        assert shop.post(f"/stock-requests/{rid}/receive", follow_redirects=False).status_code == 303
        with get_sessionmaker("main")() as db:
            assert db.get(StockRequest, rid).status == "received"
            assert db.get(Transfer, tr.id).status == "received"
            assert stock_on_hand(db, pid, 1) == 2 and stock_on_hand(db, pid, 3) == 8
        assert "Received" in shop.get(f"/orders/{o.id}").text


def test_head_office_orders_lenses_from_a_supplier_for_the_shop():
    from optiflow.models import POLine, PurchaseOrder, SOPurchaseLink, Supplier
    pid = _stocked_product("HO-RXLENS", 2, 0, kind="lens")
    ho = _head_office()
    with get_sessionmaker("main")() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 900, "rx_eye": "od", "rx_sph": "1.5",
             "rx_cyl": "-0.75", "rx_axis": "90"},
            {"product_id": pid, "qty": 1, "unit_price": 900, "rx_eye": "os", "rx_sph": "1.75"}])))
        (req,) = _requests(o.id)
        page = ho.get("/head-office").text
        # the lens powers reach the head office, so it can order the right lens
        assert "Right: SPH +1.50 · CYL -0.75 · Axis 90" in page and "Left: SPH +1.75" in page
        with get_sessionmaker("main")() as db:
            lines = db.execute(select(StockRequestLine).where(
                StockRequestLine.request_id == req.id)).scalars().all()
        # a branch manager cannot buy; the head office can
        assert shop.post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(sup)}).status_code == 403
        r = ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False, data={
            "supplier_id": str(sup), "expected": "2026-12-20",
            **{f"cost_{ln.id}": "55" for ln in lines}})
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            r_ = db.get(StockRequest, req.id)
            po = db.get(PurchaseOrder, r_.po_id)
            from optiflow.services.stock_requests import head_office_shop
            ho_id = head_office_shop(db).id
            # bought into the head office warehouse, for the shop that asked
            assert r_.status == "ordered" and (po.shop_id, po.supplier_id) == (ho_id, sup)
            assert r_.ref_no.startswith("HO-") and r_.ref_no == po.ref_no
            assert po.expected_date == datetime(2026, 12, 20)
            pls = db.execute(select(POLine).where(POLine.po_id == po.id)).scalars().all()
            assert sorted(pl.source_so_line_id for pl in pls) == sorted(ln.so_line_id for ln in lines)
            assert all(pl.unit_cost == 55 for pl in pls)
            assert db.execute(select(SOPurchaseLink).where(SOPurchaseLink.po_id == po.id)).first()
        # ordered goods count as coming: the order asks for nothing more
        assert shop.post(f"/orders/{o.id}/request-stock", follow_redirects=False).status_code == 409

        # the shop cannot receive goods that go to head office first
        assert shop.post(f"/stock-requests/{req.id}/receive", follow_redirects=False).status_code == 409
        assert ho.post(f"/head-office/po/{po.id}/receive", follow_redirects=False).status_code == 303
        with get_sessionmaker("main")() as db:
            assert db.get(StockRequest, req.id).status == "at_ho"
            assert db.get(PurchaseOrder, po.id).status == "received"
            assert stock_on_hand(db, pid, ho_id) == 2 and stock_on_hand(db, pid, 1) == 0
            assert db.get(SalesOrder, o.id).workflow_stage == "inward_qc"
        assert "Goods check" in ho.get("/head-office").text


def test_goods_received_on_the_purchase_order_close_the_request():
    from optiflow.models import PurchaseOrder, Supplier
    pid = _stocked_product("HO-PO-GRN", 2, 0)
    ho = _head_office()
    with get_sessionmaker("main")() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    with _shop_user(1) as shop:
        assert shop.post("/stock-requests/new", follow_redirects=False, data={
            "shop_id": "1", "lines": json.dumps([{"product_id": pid, "qty": 3}])}).status_code == 303
    with get_sessionmaker("main")() as db:
        rid = db.execute(select(StockRequest.id).order_by(StockRequest.id.desc())).scalar()
    assert ho.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(sup)},
                   follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        po_id = db.get(StockRequest, rid).po_id
        from optiflow.services.stock_requests import head_office_shop
        ho_id = head_office_shop(db).id
        assert db.get(PurchaseOrder, po_id).shop_id == ho_id
    r = ho.post(f"/purchasing/grn/{po_id}", follow_redirects=False, data={
        "lines": json.dumps([{"product_id": pid, "qty": 3, "unit_cost": 40}])})
    assert r.status_code == 303, r.text
    with get_sessionmaker("main")() as db:
        # at head office now; checked, then sent on to the shop
        assert db.get(StockRequest, rid).status == "at_ho"
        assert stock_on_hand(db, pid, ho_id) == 3
    assert ho.post(f"/head-office/requests/{rid}/dispatch").status_code == 409   # not checked yet
    assert ho.post(f"/head-office/requests/{rid}/check", data={"result": "pass"}).status_code == 409
    with get_sessionmaker("main")() as db:
        from optiflow.services import quality
        ticks = [k for k, _ in quality.inward_checks(db, db.get(StockRequest, rid))]
    assert ho.post(f"/head-office/requests/{rid}/check", follow_redirects=False,
                   data={"result": "pass", "tick": ticks}).status_code == 303
    assert ho.post(f"/head-office/requests/{rid}/dispatch", follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        assert db.get(StockRequest, rid).status == "sent"
        assert db.get(Transfer, db.get(StockRequest, rid).transfer_id).from_shop == ho_id
    with _shop_user(1) as shop:
        assert shop.post(f"/stock-requests/{rid}/receive", follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        assert db.get(StockRequest, rid).status == "received"
        assert stock_on_hand(db, pid, 1) == 3


def test_requests_by_hand_and_the_rules():
    pid = _stocked_product("HO-LENS", 2, 4)
    ho = _head_office()
    with _shop_user(1) as shop:
        with get_sessionmaker("main")() as db:
            svc = db.execute(select(Product).where(Product.kind == "service")).scalars().first()
        bad = [{"product_id": svc.id, "qty": 1}] if svc else [{"product_id": pid, "qty": 0}]
        assert shop.post("/stock-requests/new", data={
            "shop_id": "1", "lines": json.dumps(bad)}).status_code == 409

        r = shop.post("/stock-requests/new", follow_redirects=False, data={
            "shop_id": "1", "from_shop": "2", "note": "customer waiting",
            "lines": json.dumps([{"product_id": pid, "qty": 3}])})
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            req = db.execute(select(StockRequest).order_by(StockRequest.id.desc())).scalars().first()
            rid = req.id
            assert (req.shop_id, req.from_shop, req.note, req.order_id) == (1, 2, "customer waiting", None)
        assert "would like it from" in ho.get("/head-office").text

        # rejecting needs a reason
        assert ho.post(f"/head-office/requests/{rid}/reject", data={"reply": " "}).status_code == 409
        assert ho.post(f"/head-office/requests/{rid}/send", data={"from_shop": "2"},
                       follow_redirects=False).status_code == 303
        # once sent it cannot be cancelled
        assert shop.post(f"/stock-requests/{rid}/cancel").status_code == 409

        shop.post("/stock-requests/new", follow_redirects=False, data={
            "shop_id": "1", "lines": json.dumps([{"product_id": pid, "qty": 1}])})
        with get_sessionmaker("main")() as db:
            rid2 = db.execute(select(StockRequest.id).order_by(StockRequest.id.desc())).scalar()
        assert shop.post(f"/stock-requests/{rid2}/cancel", follow_redirects=False).status_code == 303
        assert ho.post(f"/head-office/requests/{rid2}/send", data={"from_shop": "2"}).status_code == 409
        # another shop's request is not this shop's to receive
        with _shop_user(2) as other:
            assert other.post(f"/stock-requests/{rid}/receive").status_code == 403


def test_branch_managers_ask_and_the_head_office_buys_and_moves():
    ho = _head_office()
    with _shop_user(1) as shop:
        assert shop.get("/purchasing/new").status_code == 403
        assert shop.get("/transfers/new").status_code == 403
        page = shop.get("/transfers").text
        assert "New Transfer" not in page and "Ask the head office" in page
        assert shop.get("/stock-requests").status_code == 200
    assert ho.get("/head-office").status_code == 200
    assert ho.get("/purchasing/new").status_code == 200 and ho.get("/transfers/new").status_code == 200
    assert ho.get("/pos").status_code == 403
    dash = ho.get("/dashboard").text
    assert "Requests waiting" in dash and '"path": "/head-office"' in dash
    # the head office works for every shop: it cannot be tied to one
    admin = _admin()
    r = admin.post("/users", data={"username": "ho2", "full_name": "HO Two", "role": "head_office",
                                   "password": "Strong#Pass2026x", "shop_id": "1"})
    assert "leave the shop as all shops" in r.text
    assert "Set up head office" not in admin.get("/dashboard").text


def test_head_office_is_a_warehouse_that_never_sells():
    from optiflow.services.stock_requests import head_office_shop
    with get_sessionmaker("main")() as db:
        ho = head_office_shop(db)
        assert ho.is_head_office and ho.active
        assert head_office_shop(db).id == ho.id          # one, made once
        ho_id = ho.id
    from optiflow.web import selling_shops, stock_shops
    admin = _admin()
    with get_sessionmaker("main")() as db:
        u = db.execute(select(User).where(User.username == "admin")).scalar_one()
        # not offered where things are sold, offered where stock is kept
        assert ho_id not in [s.id for s in selling_shops(db, u)]
        assert ho_id in [s.id for s in stock_shops(db, u)]
    # and refused if posted anyway
    assert admin.post("/orders/new", data={"shop_id": str(ho_id), "lines": "[]"}).status_code == 403
    assert admin.post("/quotations", data={"shop_id": str(ho_id), "lines": "[]"}).status_code == 403


def test_cancelling_the_order_withdraws_its_requests():
    pid = _stocked_product("HO-CANCEL", 3, 5)
    client = _admin()
    o = _order(_post_order(client, shop_id="1", lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 50}])))
    assert [r.status for r in _requests(o.id)] == ["pending"]
    assert client.post(f"/orders/{o.id}/cancel", follow_redirects=False).status_code == 303
    assert [r.status for r in _requests(o.id)] == ["cancelled"]


def test_editing_the_customer_updates_the_account_holder_patient():
    client = _admin()
    c = client.post("/api/customers/quick", data={"phone": "9747055505", "name": "Old Name", "birth_date": "1985-05-05", "gender": "m", "place": "Kochi"}).json()
    r = client.post(f"/customers/{c['id']}/edit", data={"name": "New Name", "phone": "9747055505",
                                                       "birth_date": "1990-02-02", "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    holder = client.get(f"/api/customers/{c['id']}/patients").json()["patients"][0]
    assert (holder["name"], holder["dob"]) == ("New Name", "1990-02-02")
