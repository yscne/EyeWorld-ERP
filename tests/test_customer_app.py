"""The customer app: signing up, ordering and booking from a phone, and what the staff see of it."""
from __future__ import annotations

import base64
import itertools
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from test_counter_workflows import _admin, app

from optiflow.db import get_sessionmaker
from optiflow.models import (AppAccount, Appointment, Category, ChangeLog, Customer, Patient, Prescription, Product,
                             SalesOrder, SalesOrderLine, Shop, ShopNotice, StockMove, StockRequest)
from optiflow.services import customers as cust_svc
from optiflow.services import reservations, sync_client  # noqa: F401
from optiflow.services import customer_app as svc

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"0" * 60).decode()
_n = itertools.count(1)


def _db():
    return get_sessionmaker("main")()


def _phone() -> str:
    return f"97{next(_n):08d}"


def _signup(phone=None, shop=1, **more):
    c = TestClient(app)
    r = c.post("/app/api/signup", json={"phone": phone or _phone(), "name": "Asha Menon", "gender": "f", "place": "Kochi",
                                       "password": "secret1", "shop_id": shop, **more})
    return c, r


def _product(kind="frame", stock=2, price=1500.0, shop=1, category=None, **more) -> int:
    with _db() as db:
        n = next(_n)
        cat = db.execute(select(Category).where(Category.name == category)).scalars().first() if category else None
        p = Product(sku=f"APP-{n}", name=more.pop("name", f"App item {n}"), kind=kind, price=price, tax_rate=0.05,
                    category_id=cat.id if cat else None, **more)
        db.add(p)
        db.flush()
        if stock:
            db.add(StockMove(product_id=p.id, shop_id=shop, qty=stock, reason="opening"))
        db.commit()
        return p.id


def _order(c, items, shop=1, **more):
    q = c.post("/app/api/quote", json={"shop_id": shop, "items": items}).json()
    return c.post("/app/api/orders", json={"shop_id": shop, "items": items, "total": q.get("total"), **more})


@pytest.mark.parametrize("gap,field", [({"name": " "}, "name"), ({"gender": ""}, "gender"), ({"place": ""}, "place"),
                                       ({"phone": "12345"}, "phone"), ({"password": "abc"}, "password"), ({"shop_id": 0}, "shop_id")])
def test_what_the_erp_needs_is_needed_in_the_app(gap, field):
    body = {"phone": _phone(), **gap}
    _, r = _signup(**{"shop": body.pop("shop_id", 1), **body})
    assert r.status_code == 409 and r.json()["field"] == field


def test_sign_up_makes_a_customer_the_staff_can_open():
    phone = _phone()
    c, r = _signup("+91 " + phone, birth_date="1990-05-04")
    assert r.status_code == 200, r.text
    with _db() as db:
        cust = cust_svc.find_by_phone(db, phone)
        assert (cust.name, cust.place, cust.source, cust.shop_id) == ("Asha Menon", "Kochi", "online", 1)
        holder = db.execute(select(Patient).where(Patient.customer_id == cust.id)).scalar_one()
        assert holder.mrd_no and holder.gender == "f"
        assert db.execute(select(ChangeLog).where(ChangeLog.entity == "app_accounts")).scalars().first()   # goes to shop computers
        assert not db.execute(select(ChangeLog).where(ChangeLog.entity == "app_sessions")).scalars().first()
    page = _admin().get(f"/customers/{cust.id}").text
    assert "Customer app" in page
    assert phone in _admin().get("/customer-app").text
    assert _signup(phone)[1].json()["field"] == "phone"            # one account for a number
    assert c.get("/app/api/start").json()["me"]["name"] == "Asha Menon"


def test_nothing_is_shown_before_signing_in():
    c = TestClient(app)
    assert c.get("/app/api/start").json()["me"] is None
    for path in ("products?shop=1", "products/1?shop=1", "lenses?shop=1", "orders", "prescriptions", "bookings", "slots?shop=1&date=2030-01-01"):
        assert c.get(f"/app/api/{path}").status_code == 401, path


def test_log_in_out_and_wrong_passwords():
    phone = _phone()
    _signup(phone)
    c = TestClient(app)
    assert c.post("/app/api/login", json={"phone": phone, "password": "secret1"}).status_code == 200
    assert c.get("/app/api/orders").status_code == 200
    c.post("/app/api/logout", json={})
    assert c.get("/app/api/orders").status_code == 401
    codes = [c.post("/app/api/login", json={"phone": phone, "password": "nope"}).status_code for _ in range(6)]
    assert codes[0] == 409 and codes[-1] == 429
    assert c.post("/app/api/login", json={"phone": phone, "password": "secret1"}).status_code == 429


def test_the_shop_picked_decides_what_is_on_show():
    here, there = _product(name="Zebrafish one"), _product(shop=2, name="Zebrafish two")
    _product(name="Zebrafish hidden", in_app=False)
    _product(name="Zebrafish free", price=0)
    _product(name="Zebrafish gone", stock=0)
    c, _ = _signup()
    ids = lambda s: [p["id"] for p in c.get(f"/app/api/products?shop={s}&q=zebrafish").json()["items"]]  # noqa: E731
    assert ids(1) == [here] and ids(2) == [there]
    assert c.get(f"/app/api/products/{there}?shop=1").json()["elsewhere"]
    with _db() as db:
        ho = db.execute(select(Shop.id).where(Shop.is_head_office == True)).scalar()  # noqa: E712
    assert ho not in [s["id"] for s in c.get("/app/api/start").json()["shops"]]
    assert c.get(f"/app/api/products?shop={ho}").status_code == 409


def test_cost_and_stock_figures_of_the_shop_stay_private():
    pid = _product(cost=432.1)
    c, _ = _signup()
    assert "432.1" not in c.get(f"/app/api/products/{pid}?shop=1").text


def test_an_order_is_a_sales_order_and_holds_the_stock():
    pid = _product(stock=1)
    c, _ = _signup()
    r = _order(c, [{"product_id": pid, "qty": 1}], note="POS sale trick")
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["number"].startswith("APP-") and o["step"] == "placed" and o["total"] == 1500 and o["can_cancel"]
    with _db() as db:
        row = db.get(SalesOrder, o["id"])
        assert row.status == "open" and row.note.startswith("App order")
        assert reservations.held(db, 1).get(pid) == 1
        assert db.execute(select(ShopNotice).where(ShopNotice.link == f"/orders/{row.id}")).scalars().first().shop_id == 1
    other, _ = _signup()
    assert "Not in stock" in _order(other, [{"product_id": pid, "qty": 1}]).json()["detail"]
    assert other.get(f"/app/api/orders/{o['id']}").status_code == 404
    assert other.post(f"/app/api/orders/{o['id']}/cancel", json={}).status_code == 404
    staff = _admin()
    assert "Confirm order" in staff.get(f"/orders/{o['id']}").text
    assert o["number"] in staff.get("/orders?app=new").text and o["number"] in staff.get("/customer-app").text
    # cancelling frees the stock
    assert c.post(f"/app/api/orders/{o['id']}/cancel", json={}).json()["step"] == "cancelled"
    assert _order(other, [{"product_id": pid, "qty": 1}]).status_code == 200


def test_price_in_the_bag_has_to_be_the_price_now():
    pid = _product(price=900)
    c, _ = _signup()
    with _db() as db:
        db.get(Product, pid).price = 950
        db.commit()
    r = c.post("/app/api/orders", json={"shop_id": 1, "items": [{"product_id": pid, "qty": 1}], "total": 900})
    assert r.status_code == 409 and r.json()["field"] == "total"
    for bad in (None, "900", {"a": 1}):
        assert c.post("/app/api/orders", json={"shop_id": 1, "items": [{"product_id": pid, "qty": 1}], "total": bad}).status_code == 409


@pytest.mark.parametrize("items", [None, [], [3], [{}], [{"product_id": "1"}], [{"product_id": 1, "qty": -1}],
                                   [{"product_id": 1, "qty": 1.5}], [{"product_id": 10 ** 9, "qty": 1}]])
def test_a_broken_basket_is_refused(items):
    c, _ = _signup()
    assert c.post("/app/api/orders", json={"shop_id": 1, "items": items, "total": 0}).status_code == 409


def test_glasses_with_typed_power_go_to_the_lens_lines_and_then_to_head_office():
    frame, lens = _product(stock=1, category="Frames"), _product("lens", stock=0, price=400, category="Lenses")
    c, _ = _signup()
    assert next(x for x in c.get("/app/api/lenses?shop=1").json() if x["id"] == lens)["pair"] == 800
    rx = {"mode": "typed", "od": {"sph": -2, "cyl": -0.5, "axis": 90}, "os": {"sph": -1.75}, "pd": 63}
    item = {"product_id": frame, "qty": 1, "lens_id": lens}
    assert _order(c, [item]).status_code == 409                                    # no power given
    bad = {**rx, "od": {"sph": -2, "cyl": -0.5}}
    assert "axis" in _order(c, [{**item, "rx": bad}]).json()["detail"]
    r = _order(c, [{**item, "rx": rx}])
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["total"] == 2300 and [x["power"] for x in o["lines"]] == ["", "-2.00 / -0.50 x 90", "-1.75"]
    with _db() as db:
        assert not db.execute(select(StockRequest).where(StockRequest.order_id == o["id"])).scalars().first()
    r = _admin().post(f"/orders/{o['id']}/app-confirm", follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        assert db.execute(select(StockRequest).where(StockRequest.order_id == o["id"])).scalars().first()
        assert db.execute(select(ShopNotice).where(ShopNotice.kind == "app_order",
                                                   ShopNotice.link == f"/orders/{o['id']}")).scalars().one().read_at
    seen = c.get(f"/app/api/orders/{o['id']}").json()
    assert seen["step"] == "making" and not seen["can_cancel"]
    assert "already started" in c.post(f"/app/api/orders/{o['id']}/cancel", json={}).json()["detail"]


def test_a_prescription_photo_reaches_the_staff_only():
    frame, lens = _product(stock=3, category="Frames"), _product("lens", stock=0, price=400, category="Lenses")
    c, _ = _signup()
    item = {"product_id": frame, "qty": 1, "lens_id": lens}
    fake = "data:image/jpeg;base64," + base64.b64encode(b"<script>").decode()
    assert _order(c, [{**item, "rx": {"mode": "photo", "photo": fake}}]).status_code == 409
    o = _order(c, [{**item, "rx": {"mode": "photo", "photo": JPEG}}]).json()
    staff = _admin()
    pic = staff.get(f"/orders/{o['id']}/app-photo/0")
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/jpeg"
    assert c.get(f"/orders/{o['id']}/app-photo/0", follow_redirects=False).status_code != 200
    # the power has to be filled in before the order is confirmed
    assert staff.post(f"/orders/{o['id']}/app-confirm", follow_redirects=False).status_code == 409


def test_contact_lenses_are_boxes_for_each_eye():
    pid = _product("contact_lens", stock=4, price=700, category="Contact Lenses")
    c, _ = _signup()
    rx = {"mode": "typed", "od": {"sph": -3}, "os": {"sph": -3.5}}
    o = _order(c, [{"product_id": pid, "qty": 2, "rx": rx}])
    assert o.status_code == 200, o.text
    assert o.json()["total"] == 2800
    assert _order(c, [{"product_id": pid, "qty": 1, "rx": rx}]).status_code == 409


def test_someone_elses_number_shows_nothing_until_the_shop_gives_a_code():
    phone = _phone()
    with _db() as db:
        cust = cust_svc.quick_create(db, phone=phone, name="Real Owner", gender="m", place="Thrissur")
        db.add(Prescription(customer_id=cust.id, right_sphere=-4.25, left_sphere=-4.5, number=f"PRX-T{phone[-4:]}"))
        db.add(SalesOrder(number=f"OLD-{phone[-5:]}", shop_id=1, customer_id=cust.id, total=99))
        db.commit()
        cid = cust.id
    c, r = _signup(phone, name="Some Body")
    assert r.status_code == 200 and "Real Owner" not in r.text and not r.json()["confirmed"]
    assert c.get("/app/api/prescriptions").json() == [] and c.get("/app/api/orders").json() == []
    c.post("/app/api/me", json={"name": "Changed", "gender": "f", "place": "Elsewhere"})
    with _db() as db:
        assert db.get(Customer, cid).name == "Real Owner"
    assert c.post("/app/api/code", json={"code": ""}).status_code == 409
    assert _admin().post(f"/customers/{cid}/app-code", follow_redirects=False).status_code == 303
    with _db() as db:
        code = db.execute(select(AppAccount.code).where(AppAccount.customer_id == cid)).scalar_one()
    assert code in _admin().get(f"/customers/{cid}").text
    # the owner takes the account back: a new password, and the other phone is signed out
    owner = TestClient(app)
    assert owner.post("/app/api/reset", json={"phone": phone, "code": code, "password": "mine-now"}).json()["confirmed"]
    assert owner.get("/app/api/prescriptions").json()[0]["od"]["sph"] == -4.25
    assert len(owner.get("/app/api/orders").json()) == 1
    assert c.get("/app/api/orders").status_code == 401
    assert owner.post("/app/api/code", json={"code": code}).status_code == 409       # works once
    # another customer cannot order with this prescription
    rx = owner.get("/app/api/prescriptions").json()[0]["id"]
    frame, lens = _product(category="Frames"), _product("lens", stock=0, category="Lenses")
    item = [{"product_id": frame, "qty": 1, "lens_id": lens, "rx": {"mode": "saved", "id": rx}}]
    assert _order(_signup()[0], item).status_code == 409
    assert _order(owner, item).json()["lines"][1]["power"] == "-4.25"


def test_booking_an_eye_test_reaches_the_diary():
    c, _ = _signup()
    day = f"{datetime.now() + timedelta(days=3):%Y-%m-%d}"
    slots = c.get(f"/app/api/slots?shop=1&date={day}").json()
    body = {"shop_id": 1, "date": day, "time": slots[2], "purpose": "exam"}
    assert c.post("/app/api/bookings", json=body).status_code == 200
    assert slots[2] not in c.get(f"/app/api/slots?shop=1&date={day}").json()
    assert c.post("/app/api/bookings", json=body).json()["field"] == "time"
    assert "Asha Menon" in _admin().get(f"/appointments/day?date={day}").text
    bid = c.get("/app/api/bookings").json()[0]["id"]
    other, _ = _signup()
    assert other.post(f"/app/api/bookings/{bid}/cancel", json={}).status_code == 409
    assert c.post(f"/app/api/bookings/{bid}/cancel", json={}).json()[0]["status"] == "cancelled"
    assert slots[2] in c.get(f"/app/api/slots?shop=1&date={day}").json()
    assert c.get("/app/api/slots?shop=1&date=2020-01-01").status_code == 409


def test_deleting_the_account_keeps_the_shops_records():
    phone = _phone()
    c, _ = _signup(phone)
    o = _order(c, [{"product_id": _product(), "qty": 1}]).json()
    assert c.post("/app/api/close", json={"password": "wrong!"}).status_code == 409
    assert c.post("/app/api/close", json={"password": "secret1"}).status_code == 200
    assert c.get("/app/api/orders").status_code == 401
    with _db() as db:
        assert db.get(SalesOrder, o["id"]) and cust_svc.find_by_phone(db, phone)
        assert db.execute(select(func.count(AppAccount.id)).where(AppAccount.phone_key == phone)).scalar() == 0
    again, r = _signup(phone)
    assert r.status_code == 200 and again.get("/app/api/orders").json() == []


def test_the_public_address_opens_the_app_and_nothing_else():
    c = TestClient(app)
    funnel = {"tailscale-funnel-request": "?1"}
    assert c.get("/app/api/start", headers=funnel).status_code == 200
    for path in ("/", "/login", "/orders", "/appointments", "/approvals", "/static/style.css", "/sync/pull", "/healthz", "/shop"):
        assert c.get(path, headers=funnel, follow_redirects=False).status_code == 404, path
    assert c.post("/login", headers=funnel, data={}).status_code == 404
    assert c.post("/app/api/login", content=b"x", headers={"content-length": "99999999"}).status_code == 413
    assert c.get("/app/static/..%2F..%2Fmain.py").status_code == 404
    assert c.get("/app/photo/..%2f..%2fconfig.yaml").status_code == 404


def test_the_app_can_be_switched_off_and_shops_left_out():
    admin = _admin()
    with _db() as db:
        sell = [str(s.id) for s in svc.shops(db)]
    try:
        admin.post("/customer-app/settings", data={"enabled": "on", "name": "Test Optics", "shop": sell[:1]})
        got = TestClient(app).get("/app/api/start").json()
        assert got["name"] == "Test Optics" and [str(s["id"]) for s in got["shops"]] == sell[:1]
        admin.post("/customer-app/settings", data={"name": "Test Optics", "shop": sell})
        assert TestClient(app).get("/app/api/start").status_code == 503
    finally:
        admin.post("/customer-app/settings", data={"enabled": "on", "name": "Silvan Eye Optics", "shop": sell})


def test_product_photos_show_in_the_app():
    pid, staff = _product(), _admin()
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 30
    assert staff.post(f"/products/{pid}/photos", files={"photo": ("a.png", b"<svg>", "image/png")}).status_code == 409
    assert staff.post(f"/products/{pid}/photos", files={"photo": ("a.png", png, "image/png")}, follow_redirects=False).status_code == 303
    c, _ = _signup()
    name = c.get(f"/app/api/products/{pid}?shop=1").json()["photo"]
    assert c.get(f"/app/photo/{name}").content == png
    assert name in staff.get(f"/products/{pid}/edit").text


def test_only_so_many_orders_wait_at_once():
    pid = _product(stock=20)
    c, _ = _signup()
    codes = [_order(c, [{"product_id": pid, "qty": 1}]).status_code for _ in range(svc.MOST_WAITING + 1)]
    assert codes == [200] * svc.MOST_WAITING + [409]
    with _db() as db:
        assert db.execute(select(func.count(SalesOrderLine.id)).where(SalesOrderLine.product_id == pid)).scalar() == svc.MOST_WAITING
        assert db.execute(select(func.count(Appointment.id)).where(Appointment.app_account_id == 0)).scalar() == 0


def test_the_web_app_on_vercel_reaches_the_erp_with_its_key():
    admin = _admin()
    page = admin.get("/customer-app").text
    assert admin.post("/customer-app/key", follow_redirects=False).status_code == 303
    with _db() as db:
        key = svc.settings(db)["host_key"]
    assert len(key) >= 32 and key not in page and key in admin.get("/customer-app").text
    _, r = _signup()
    login = {"phone": r.json()["phone"], "password": "secret1"}
    browser = {"origin": "https://silvan.example.app", "sec-fetch-site": "same-origin"}
    c = TestClient(app)
    # another website cannot use the app, and neither can a guessed key
    assert c.post("/app/api/login", json=login, headers=browser).status_code == 403
    assert c.post("/app/api/login", json=login, headers={**browser, "x-app-key": "guess"}).status_code == 403
    hosted = {**browser, "x-app-key": key, "x-real-ip": "203.0.113.9"}
    assert c.post("/app/api/login", json=login, headers={**hosted, "sec-fetch-site": "cross-site"}).status_code == 403
    r = c.post("/app/api/login", json=login, headers=hosted)
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
    # the key opens the app only
    assert c.post("/login", data={}, headers=hosted).status_code == 403
    admin.post("/customer-app/key")
    assert c.post("/app/api/login", json=login, headers=hosted).status_code == 403


def test_limits_count_the_customer_and_not_the_host():
    from starlette.requests import Request
    from optiflow.security import client_ip
    scope = {"type": "http", "headers": [(b"x-real-ip", b"203.0.113.9")], "client": ("100.64.0.1", 1)}
    assert client_ip(Request(dict(scope))) == "100.64.0.1"          # anyone can send that header
    assert client_ip(Request({**scope, "of_visitor": "203.0.113.9"})) == "203.0.113.9"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js, as Vercel has")
def test_the_vercel_build_is_the_same_app(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for part in ("scripts/build_vercel.mjs", "vercel.json"):
        (tmp_path / part).parent.mkdir(exist_ok=True)
        shutil.copy(root / part, tmp_path / part)
    shutil.copytree(root / "optiflow/static/customer", tmp_path / "optiflow/static/customer")
    conf = json.loads((tmp_path / "vercel.json").read_text())

    def build(**env):
        return subprocess.run(conf["buildCommand"].split(), cwd=tmp_path, capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], **env})
    r = build(ERP_URL="https://pc.example.ts.net:8443/login")
    assert r.returncode == 1 and "ERP_URL" in r.stderr and "ERP_KEY" in r.stderr
    r = build(ERP_URL="https://pc.example.ts.net:8443/app", ERP_KEY="k" * 43)
    assert r.returncode == 0, r.stderr
    out = tmp_path / conf["outputDirectory"] / "app"
    made = {str(f.relative_to(out)) for f in out.rglob("*") if f.is_file()}
    assert {"index.html", "manifest.json", "sw.js", "static/app.js", "static/app.css"} <= made
    assert not any(b"{{" in (out / f).read_bytes() for f in ("index.html", "manifest.json", "sw.js"))
    assert "k" * 43 not in "".join((out / f).read_text() for f in ("index.html", "sw.js", "static/app.js"))
    c = TestClient(app)
    assert c.get("/app/manifest.json").json() == json.loads((out / "manifest.json").read_text())
    assert c.get("/app/static/app.js").content == (out / "static/app.js").read_bytes()
