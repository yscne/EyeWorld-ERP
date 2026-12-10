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

HO = 3   # the test head office: an existing location, put back afterwards


@contextmanager
def _head_office():
    client = _admin()
    r = client.post("/head-office/setup", data={"shop_id": str(HO)}, follow_redirects=False)
    assert r.status_code == 303, r.text
    try:
        yield client
    finally:
        with get_sessionmaker("main")() as db:
            db.get(Shop, HO).is_head_office = False
            db.commit()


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
        "phone": "9747055599", "name": "Later", "birth_date": future}).status_code == 409

    kid = client.post(f"/api/customers/{c['id']}/patients", data={
        "name": "Anvi Rahul", "relation": "child", "birth_date": "2018-06-01"}).json()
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
        nxt = next_order_number(db)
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
    c = client.post("/api/customers/quick", data={"phone": "9747055504", "name": "Joseph K"}).json()
    dad = client.post(f"/api/customers/{c['id']}/patients", data={
        "name": "Kurian K", "relation": "parent", "birth_date": "1950-01-01"}).json()
    r = client.post(f"/customers/{c['id']}/prescription", data={
        "patient_id": str(dad["id"]), "right_sphere": "1.5", "left_sphere": "1.75"},
        follow_redirects=False)
    assert r.status_code == 303
    rx = client.get(f"/api/customers/{c['id']}/prescriptions").json()
    assert rx[0]["patient_id"] == dad["id"]
    page = client.get(f"/customers/{c['id']}").text
    assert "Patients on this account" in page and "Kurian K" in page


# ------------------------------------------------------------- head office
def test_order_short_of_stock_asks_head_office_which_sends_it():
    pid = _stocked_product("HO-FRAME", HO, 10)
    with _head_office() as client:
        o = _order(_post_order(client, shop_id="1", lines=json.dumps(
            [{"product_id": pid, "qty": 2, "unit_price": 100}])))
        reqs = _requests(o.id)
        assert len(reqs) == 1 and reqs[0].status == "pending" and reqs[0].shop_id == 1
        assert _req_lines(reqs[0].id) == [(pid, 2.0)]
        rid = reqs[0].id
        # asking again adds nothing: the shortage is already requested
        assert client.post(f"/orders/{o.id}/request-stock", follow_redirects=False).status_code == 409

        page = client.get("/head-office").text
        assert reqs[0].number in page and o.number in page

        # a manager tied to a shop is not head office staff
        with _shop_user(1) as shop_client:
            assert shop_client.post(f"/stock-requests/{rid}/send",
                                    data={"from_shop": str(HO)}).status_code == 403
            assert shop_client.get("/stock-requests").status_code == 200

        # not enough at shop 2: refused; from the head office: sent as a transfer
        r = client.post(f"/stock-requests/{rid}/send", data={"from_shop": "2"})
        assert r.status_code == 409 and "has only" in r.text
        r = client.post(f"/stock-requests/{rid}/send", data={"from_shop": str(HO), "reply": "On today's van"},
                        follow_redirects=False)
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            req = db.get(StockRequest, rid)
            tr = db.get(Transfer, req.transfer_id)
            assert (req.status, req.from_shop, req.reply) == ("sent", HO, "On today's van")
            assert (tr.from_shop, tr.to_shop, tr.status) == (HO, 1, "in_transit")
            assert stock_on_hand(db, pid, 1) == 0
        assert client.post(f"/stock-requests/{rid}/send", data={"from_shop": str(HO)}).status_code == 409

        assert client.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
        with get_sessionmaker("main")() as db:
            assert db.get(StockRequest, rid).status == "received"
            assert stock_on_hand(db, pid, 1) == 2 and stock_on_hand(db, pid, HO) == 8
        assert "Received" in client.get(f"/orders/{o.id}").text


def test_shop_requests_from_another_shop_and_head_office_rules():
    pid = _stocked_product("HO-LENS", 2, 4)
    with _head_office() as client:
        with get_sessionmaker("main")() as db:
            svc = db.execute(select(Product).where(Product.kind == "service")).scalars().first()
        bad = [{"product_id": svc.id, "qty": 1}] if svc else [{"product_id": pid, "qty": 0}]
        assert client.post("/stock-requests/new", data={
            "shop_id": "1", "lines": json.dumps(bad)}).status_code == 409
        # the head office does not ask itself
        assert client.post("/stock-requests/new", data={
            "shop_id": str(HO), "lines": json.dumps([{"product_id": pid, "qty": 1}])}).status_code == 409

        r = client.post("/stock-requests/new", follow_redirects=False, data={
            "shop_id": "1", "from_shop": "2", "note": "customer waiting",
            "lines": json.dumps([{"product_id": pid, "qty": 3}])})
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            req = db.execute(select(StockRequest).order_by(StockRequest.id.desc())).scalars().first()
            rid = req.id
            assert (req.shop_id, req.from_shop, req.note, req.order_id) == (1, 2, "customer waiting", None)
        assert "would like it from" in client.get("/head-office").text

        # rejecting needs a reason; "ordering it in" keeps it open
        assert client.post(f"/stock-requests/{rid}/reject", data={"reply": " "}).status_code == 409
        assert client.post(f"/stock-requests/{rid}/ordering", data={"reply": "PO raised"},
                           follow_redirects=False).status_code == 303
        r = client.post(f"/stock-requests/{rid}/send", data={"from_shop": "2"}, follow_redirects=False)
        assert r.status_code == 303
        with get_sessionmaker("main")() as db:
            tr = db.get(Transfer, db.get(StockRequest, rid).transfer_id)
            assert (tr.from_shop, tr.to_shop) == (2, 1)

        r = client.post("/stock-requests/new", follow_redirects=False, data={
            "shop_id": "2", "lines": json.dumps([{"product_id": pid, "qty": 1}])})
        with get_sessionmaker("main")() as db:
            rid2 = db.execute(select(StockRequest.id).order_by(StockRequest.id.desc())).scalar()
        assert client.post(f"/stock-requests/{rid2}/cancel", follow_redirects=False).status_code == 303
        assert client.post(f"/stock-requests/{rid2}/send", data={"from_shop": str(HO)}).status_code == 409


def test_head_office_setup():
    client = _admin()
    assert "Set up the head office" in client.get("/head-office").text
    assert client.get("/stock-requests").status_code == 200
    # orders make no requests while there is no head office
    pid = _stocked_product("HO-NONE", 2, 1)
    o = _order(_post_order(client, shop_id="1", lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 50}])))
    assert _requests(o.id) == []
    with _head_office():
        assert client.post("/head-office/setup", data={"name": "Second HQ"}).status_code == 409
        with _shop_user(1) as shop_client:
            assert shop_client.get("/head-office").status_code == 403
            assert shop_client.post("/head-office/setup", data={"name": "X"}).status_code == 403


def test_head_office_in_the_top_shop_switcher_and_order_cancel_withdraws_requests():
    client = _admin()
    assert "Set up head office…" in client.get("/dashboard").text
    pid = _stocked_product("HO-CANCEL", HO, 5)
    with _head_office():
        page = client.get("/dashboard").text
        assert 'data-ho="1"' in page and "★ OptiFlow Plaza — North (head office)" in page and "Set up head office…" not in page
        o = _order(_post_order(client, shop_id="1", lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 50}])))
        assert [r.status for r in _requests(o.id)] == ["pending"]
        assert client.post(f"/orders/{o.id}/cancel", follow_redirects=False).status_code == 303
        assert [r.status for r in _requests(o.id)] == ["cancelled"]


def test_editing_the_customer_updates_the_account_holder_patient():
    client = _admin()
    c = client.post("/api/customers/quick", data={"phone": "9747055505", "name": "Old Name"}).json()
    r = client.post(f"/customers/{c['id']}/edit", data={"name": "New Name", "phone": "9747055505",
                                                       "birth_date": "1990-02-02", "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    holder = client.get(f"/api/customers/{c['id']}/patients").json()["patients"][0]
    assert (holder["name"], holder["dob"]) == ("New Name", "1990-02-02")
