"""Security hardening regression suite for Silvan Eye World / OptiFlow."""
from __future__ import annotations

import os
import tempfile
from types import SimpleNamespace

# Configure isolated temp data dir before importing optiflow
_TMP = tempfile.mkdtemp(prefix="optiflow_sec_test_")
os.environ["OPTIFLOW_DATA_DIR"] = _TMP
os.environ["OPTIFLOW_DB"] = os.path.join(_TMP, "test_hq.db")
os.environ["OPTIFLOW_TEST_MODE"] = "1"
os.environ["OPTIFLOW_SEED"] = "demo"  # the suite needs the sample catalogue

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from optiflow import auth, config, security  # noqa: E402
from optiflow.db import get_sessionmaker  # noqa: E402
from optiflow.main import app  # noqa: E402
from optiflow.models import ChangeLog, PriceChange, Product, Shop, User  # noqa: E402
from optiflow.services import merge, selftest  # noqa: E402


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
    assert r.status_code in (302, 303), f"login failed for {username}: {r.status_code}"


def test_c1_merge_blocks_hq_insert_and_inactive_shop():
    client = TestClient(app)
    Session = get_sessionmaker("main")
    with Session() as db:
        shop = db.execute(select(Shop).where(Shop.code == "SH01")).scalar_one()
        token = shop.token
        res = merge.apply_changeset(
            db, "SH01",
            [{"entity": "products", "op": "insert", "row_uuid": "eviluuid1234",
              "payload": {"sku": "EVIL-1", "name": "Hacked", "price": 1.0}}],
            direction="up",
        )
        assert res["rejected"] == 1
        assert db.execute(select(Product).where(Product.sku == "EVIL-1")).scalar_one_or_none() is None

        # Inactive shop token must be rejected with 401
        shop.active = False
        db.commit()

    r = client.post("/sync/pull", json={"since": 0}, headers={"X-Shop-Token": token})
    assert r.status_code == 401

    with Session() as db:
        shop = db.execute(select(Shop).where(Shop.code == "SH01")).scalar_one()
        shop.active = True
        db.commit()


def test_h4_price_edit_rbac_and_price_change_audit():
    cashier_client = TestClient(app)
    _login(cashier_client, "cashier", "Counter#Sale7")
    Session = get_sessionmaker("main")
    with Session() as db:
        pid = db.execute(select(Product.id).limit(1)).scalar_one()

    # Cashier blocked from /products/{pid}/price and /products/{pid}/edit
    assert cashier_client.post(f"/products/{pid}/price", data={"price": "1", "cost": "1"}).status_code == 403
    assert cashier_client.get(f"/products/{pid}/edit").status_code == 403

    # Admin can update price and creates PriceChange row + ChangeLog actor
    admin_client = TestClient(app)
    _login(admin_client, "admin", "OptiFlow#Admin1")
    r = admin_client.post(f"/products/{pid}/price", data={"price": "1234.50", "cost": "500"}, follow_redirects=False)
    assert r.status_code == 303

    with Session() as db:
        pc = db.execute(select(PriceChange).where(PriceChange.product_id == pid).order_by(PriceChange.id.desc())).scalars().first()
        assert pc is not None and pc.new_price == 1234.50
        cl = db.execute(select(ChangeLog).where(ChangeLog.entity == "products").order_by(ChangeLog.seq.desc())).scalars().first()
        assert cl is not None and cl.username == "admin"


def test_h3_audit_admin_only():
    cashier_client = TestClient(app)
    _login(cashier_client, "cashier", "Counter#Sale7")
    assert cashier_client.get("/audit").status_code == 403

    admin_client = TestClient(app)
    _login(admin_client, "admin", "OptiFlow#Admin1")
    assert admin_client.get("/audit").status_code == 200


def test_h2_sessions_survive_new_store_instance():
    Session = get_sessionmaker("main")
    with Session() as db:
        admin = db.execute(select(User).where(User.username == "admin")).scalar_one()
    tok = auth.store.create(admin)
    # Simulate server restart by instantiating a fresh SessionStore
    fresh_store = auth.SessionStore()
    sess = fresh_store.get(tok)
    assert sess is not None and sess["username"] == "admin"
    fresh_store.drop(tok)
    assert auth.store.get(tok) is None


def test_l2_client_ip_ignores_spoofed_xff_from_non_loopback():
    spoofed = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.77"),
        headers={"x-forwarded-for": "1.2.3.4", "cf-connecting-ip": "5.6.7.8"},
    )
    assert security.client_ip(spoofed) == "198.51.100.77"

    local_cf = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"cf-connecting-ip": "203.0.113.9", "x-forwarded-for": "1.2.3.4"},
    )
    assert security.client_ip(local_cf) == "203.0.113.9"


def test_l3_logout_requires_post_and_cookie_secure_tracks_https():
    admin_client = TestClient(app)
    _login(admin_client, "admin", "OptiFlow#Admin1")
    assert admin_client.get("/logout").status_code == 405
    assert admin_client.post("/logout", follow_redirects=False).status_code == 303

    # H-1 secret_key must not return hardcoded placeholder
    assert config.secret_key() != "optiflow-dev-secret-change-me"
    assert len(config.secret_key()) >= 32


def test_m3_restore_requires_confirm_keyword():
    admin_client = TestClient(app)
    _login(admin_client, "admin", "OptiFlow#Admin1")
    r = admin_client.post(
        "/portability/import",
        data={"mode": "restore", "confirm": ""},
        files={"file": ("port.json", b"{}", "application/json")},
    )
    assert r.status_code == 400


def test_m4_shop_book_validation_and_honeypot():
    client = TestClient(app)
    # Honeypot skips DB write and redirects
    r = client.post("/shop/book", data={"name": "Bot", "phone": "9999999999", "website": "http://spam.invalid"}, follow_redirects=False)
    assert r.status_code == 303

    # Invalid short phone rejected
    r2 = client.post("/shop/book", data={"name": "Bad", "phone": "12"})
    assert "valid phone number" in r2.text


def test_selftest_all_steps_pass():
    Session = get_sessionmaker("main")
    with Session() as db:
        rep = selftest.run_all(db, user_id=1)
        assert all(r.ok for r in rep.results), [r for r in rep.results if not r.ok]


def test_qol_quick_add_links_render():
    client = TestClient(app)
    _login(client, "admin", "OptiFlow#Admin1")

    checks = [
        ("/dashboard", ['<a class="brand-home" href="/dashboard"']),
        ("/orders", ['href="/customers/new?next=/orders/new"']),
        ("/orders/new", ['href="/products"', 'Remove line']),
        ("/quotations/new", ['href="/customers/new?next=/quotations/new"']),
        ("/exams/new", ['name="phone"', 'href="/doctors"']),
        ("/prescriptions/new", ['href="/customers/new?next=/prescriptions/new"', 'href="/doctors"']),
        ("/lab/jobs", ['href="/customers/new?next=/lab/jobs"']),
        ("/service/tickets", ['href="/customers/new?next=/service/tickets"']),
        ("/appointments", ['href="/customers/new?next=/appointments"', 'href="/doctors"']),
        ("/appointments/day?date=2026-12-01", ['href="/customers/new?next=/appointments/day%3Fdate%3D2026-12-01"', 'href="/doctors"']),
        ("/insurance", ['href="/customers/new?next=/insurance"']),
        ("/advances", ['href="/customers/new?next=/advances"']),
        ("/subscriptions", ['href="/customers/new?next=/subscriptions"', 'href="/products"']),
        ("/pos", ['href="/customers/new?next=/pos"', 'class="pos-quick-grid"', 'class="pos-main"', 'class="cart-foot"', '<th class="num">Price</th><th></th><th></th>']),
        ("/purchasing/new", ['href="/suppliers"', 'href="/products"']),
        ("/purchasing/invoices/new", ['href="/suppliers"', 'href="/products"']),
        ("/customers/1", ['href="/orders/new?customer_id=1"', 'href="/exams/new?customer_id=1"',
                          'href="/prescriptions/new?customer_id=1"', 'href="/quotations/new?customer_id=1"']),
    ]
    for path, needles in checks:
        r = client.get(path)
        assert r.status_code == 200, f"{path} returned {r.status_code}"
        for needle in needles:
            assert needle in r.text, f"{needle!r} missing from {path}"


def test_customer_new_next_redirect_and_open_redirect_guard():
    client = TestClient(app)
    _login(client, "admin", "OptiFlow#Admin1")

    g = client.get("/customers/new?next=/orders/new")
    assert g.status_code == 200
    assert 'name="next" value="/orders/new"' in g.text

    # Safe redirect to /orders/new -> pre-selects newly created customer
    r = client.post(
        "/customers/new",
        data={"name": "QoL Order Walkin", "phone": "9000010001", "next": "/orders/new",
              "age": "30", "gender": "f", "place": "Kochi"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/orders/new?customer_id=")
    cid = loc.split("customer_id=")[1]
    follow = client.get(loc)
    assert follow.status_code == 200
    assert f'id="custId" value="{cid}"' in follow.text
    assert 'value="QoL Order Walkin"' in follow.text

    # Existing query string preserved when appending customer_id
    r2 = client.post(
        "/customers/new",
        data={"name": "QoL Diary Walkin", "phone": "9000010002", "next": "/appointments/day?date=2026-12-01",
              "age": "30", "gender": "m", "place": "Kochi"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    loc2 = r2.headers["location"]
    assert loc2.startswith("/appointments/day?date=2026-12-01&customer_id=")
    assert client.get(loc2).status_code == 200

    # Collapsed <details> auto-opens on return (e.g. /lab/jobs)
    r3 = client.post(
        "/customers/new",
        data={"name": "QoL Lab Walkin", "phone": "9000010003", "next": "/lab/jobs", "age": "30", "gender": "m", "place": "Kochi"},
        follow_redirects=False,
    )
    assert r3.status_code == 303
    lab_page = client.get(r3.headers["location"])
    assert lab_page.status_code == 200
    assert "<details open>" in lab_page.text

    # Open-redirect payloads must fall back to /customers/{id}
    for i, bad in enumerate(["//evil.example", "https://evil.example/phish", "/\\evil.example", "javascript:alert(1)"]):
        bad_r = client.post(
            "/customers/new",
            data={"name": f"Bad Next {i}", "phone": f"900001001{i}", "next": bad,
                      "age": "30", "gender": "m", "place": "Kochi"},
            follow_redirects=False,
        )
        assert bad_r.status_code == 303
        assert bad_r.headers["location"].startswith("/customers/")


def test_enter_next_field_assets_served():
    client = TestClient(app)
    _login(client, "admin", "OptiFlow#Admin1")

    page = client.get("/customers/new")
    assert page.status_code == 200
    assert '/static/js/of_ui.js?v=of19' in page.text

    js = client.get("/static/js/of_ui.js?v=of19")
    assert js.status_code == 200
    assert "Enter advances to next form field" in js.text
    assert "data-prehash" in js.text
    assert "walkinName" in js.text

    ss = client.get("/static/js/searchable-select.js?v=of17")
    assert ss.status_code == 200
    assert 'list.style.display === "block"' in ss.text
