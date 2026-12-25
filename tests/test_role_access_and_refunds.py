"""Refunds go back the way the sale was paid, and staff only reach their own screens."""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import func, select

from optiflow.models import Account, JournalEntry, JournalLine, Payment, Product, Receivable, Sale
from optiflow.templates_ctx import SIDEBAR
from test_counter_workflows import _admin, _order, _post_order, _sale, _stocked_product, _till_open
from test_visit_flow import _db, _line, _login


def _product(sku: str) -> int:
    pid = _stocked_product(sku, 1, 10)
    with _db() as db:
        db.get(Product, pid).tax_rate = 0
        db.commit()
    return pid


def _refund_lines(sale_id: int) -> tuple[dict, dict]:
    """Payments and ledger credits on the refund of a sale."""
    with _db() as db:
        back = db.execute(select(Sale).where(Sale.ref_sale_id == sale_id)).scalar_one()
        pays = {p.method: p.amount for p in db.execute(select(Payment).where(Payment.sale_id == back.id)).scalars()}
        credits = dict(db.execute(
            select(Account.code, func.sum(JournalLine.credit)).join(Account, Account.id == JournalLine.account_id)
            .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
            .where(JournalEntry.source == "refund", JournalEntry.ref_id == back.id, JournalLine.credit > 0)
            .group_by(Account.code)).all())
        return pays, credits


def test_a_split_sale_is_refunded_by_the_same_methods_and_only_once():
    client = _admin()
    pid = _product("REFSPLIT")
    with _till_open(1):
        sale = _sale(client.post("/pos/checkout", data={"cart": json.dumps({
            "shop_id": 1, "items": [_line(pid, 100, 3, discount=0)], "walkin_name": "Split", "walkin_phone": "9000077001",
            "payments": [{"method": "cash", "amount": 120}, {"method": "wallet", "amount": 180}]})},
            follow_redirects=False))
        assert client.post(f"/pos/refund/{sale.id}", follow_redirects=False).status_code == 303
    pays, credits = _refund_lines(sale.id)
    assert pays == {"cash": 120, "wallet": 180}
    assert (credits["1100"], credits["1110"]) == (120, 180)
    again = client.post(f"/pos/refund/{sale.id}")
    assert again.status_code == 409 and "already been refunded" in again.text
    note = client.post("/credit-notes", data={"sale_id": sale.id, "reason": "wants money again", "total": "10"})
    assert note.status_code == 409


def test_refunding_an_unpaid_bill_clears_the_debt_and_returns_only_what_was_paid():
    client = _admin()
    pid = _product("REFDEBT")
    order = _order(_post_order(client, customer_name="Owes", customer_phone="9000077002",
                               lines=json.dumps([_line(pid, 100, 2)])))
    client.post(f"/orders/{order.id}/collect", data={"amount": "50", "method": "card"})
    with _db() as db:
        from optiflow.models import SalesOrderLine
        line = db.execute(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)).scalar_one()
    client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line}": "2"})
    with _db() as db:
        sale = db.execute(select(Sale).where(Sale.order_id == order.id)).scalar_one()
    client.post(f"/pos/refund/{sale.id}")
    pays, credits = _refund_lines(sale.id)
    assert pays == {"card": 50}
    assert (credits["1200"], credits["1110"]) == (150, 50) and "1100" not in credits
    with _db() as db:
        rec = db.execute(select(Receivable).where(Receivable.sale_id == sale.id)).scalar_one()
        assert rec.status == "paid" and rec.amount - rec.paid == pytest.approx(0)


@pytest.mark.parametrize("role", [r for r in SIDEBAR if r != "admin"])
def test_every_menu_entry_opens(role):
    client = _login(f"menu_{role}", role, shop_id=None if role == "head_office" else 1)
    page = client.get("/dashboard").text
    paths = set(re.findall(r'"path": "(/[^"]*)"', page)) | set(re.findall(r'"hub": "(/[^"]*)"', page))
    assert len(paths) >= (2 if role == "doctor" else 6)  # the doctor needs only two screens
    assert {p: s for p in paths if (s := client.get(p).status_code) != 200} == {}


def test_counter_staff_cannot_reach_the_books_or_tax_settings():
    cashier = _login("menu_cashier", "cashier")
    for path in ("/coa", "/recurring", "/recon", "/taxes", "/tax-settings", "/pnl-detail", "/petty", "/gst", "/promotions"):
        assert cashier.get(path).status_code == 403, path
    assert cashier.post("/tax-settings", data={}).status_code == 403
    assert cashier.post("/recurring/post-month", data={}).status_code == 403
    assert cashier.post("/approvals/rules", data={"name": "x", "threshold": "99"}).status_code == 403
    assert _login("menu_hr_officer", "hr_officer").get("/prescriptions").status_code == 403
    assert _login("menu_head_office", "head_office", shop_id=None).get("/backorders").status_code == 200


def test_an_expense_claims_no_gst_unless_the_bill_has_it():
    page = _admin().get("/expenses").text
    rates = re.findall(r'<option value="([\d.]+)">', page[page.index('name="vat_rate"'):page.index("</select>", page.index('name="vat_rate"'))])
    assert rates[0] == "0" and "0.18" in rates and "0.15" not in rates


def test_the_invoice_of_an_order_names_the_product_not_only_the_brand():
    client = _admin()
    pid = _product("NAMED")
    with _db() as db:
        from optiflow.models import Brand, SalesOrderLine
        brand = Brand(name="Zephyr")
        db.add(brand)
        db.flush()
        p = db.get(Product, pid)
        p.name, p.brand_id = "Round Classic 49", brand.id
        db.commit()
    order = _order(_post_order(client, customer_name="Named", customer_phone="9000077003", lines=json.dumps([_line(pid)])))
    with _db() as db:
        line = db.execute(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id)).scalar_one()
    client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line}": "1"})
    with _db() as db:
        sale = db.execute(select(Sale.id).where(Sale.order_id == order.id)).scalar_one()
    for page in ("invoice", "receipt"):
        assert "Zephyr Round Classic 49" in client.get(f"/pos/{page}/{sale}").text


def test_side_screens_are_under_others_and_daily_ones_are_not():
    menu = {s["title"]: [i["path"] for i in s["items"]] for s in SIDEBAR["admin"]}
    assert list(menu)[-1] == "Others" and {"/tryon", "/camps", "/petty"} <= set(menu["Others"])
    assert "/sync" in menu["Admin"]
    assert not {"/lab/jobs", "/warranty", "/promotions", "/crm/recalls"} & set(menu["Others"])
    cashier = {s["title"]: [i["path"] for i in s["items"]] for s in SIDEBAR["cashier"]}
    assert cashier["Others"] == ["/tryon", "/try3d"] and "/orders/new" in cashier["Billing"]


def test_no_page_shows_the_starting_passwords():
    import io
    import zipfile

    from fastapi.testclient import TestClient

    from optiflow.main import app
    from optiflow.seed import SAMPLE_PASSWORDS
    client = _admin()
    doc = zipfile.ZipFile(io.BytesIO(client.get("/help/training.docx").content)).read("word/document.xml").decode()
    for text in (TestClient(app).get("/login").text, client.get("/help").text, client.get("/help/training").text, doc):
        assert len(text) > 1000
        assert not [w for w in (*SAMPLE_PASSWORDS.values(), "LensCraft#9z") if w in text]


def test_only_an_admin_can_reset_the_data():
    manager = _login("menu_manager", "manager")
    assert manager.get("/reports/training").status_code == 403
    for path in ("/reports/training/reset", "/reports/training/load", "/reports/demo/run"):
        assert manager.post(path, data={"confirm": "RESET"}).status_code == 403
    assert _admin().get("/reports/training").status_code == 200


def test_any_password_can_be_set_and_stays():
    from fastapi.testclient import TestClient

    from optiflow.main import app
    from optiflow.models import User
    from optiflow.security import prehash
    from optiflow.seed import _upgrade_old_starter_passwords

    def signs_in(password):
        r = TestClient(app).post("/login", data={"username": "freely", "password": password}, follow_redirects=False)
        return r.headers.get("location") if r.status_code == 303 else None
    client = _admin()
    client.post("/users", data={"username": "freely", "full_name": "Freely Set", "role": "cashier", "shop_id": "1", "password": "1"})
    assert signs_in("1") == "/dashboard"
    with _db() as db:
        uid = db.execute(select(User.id).where(User.username == "freely")).scalar_one()
    for password in ("freely", "my shop", "123456"):
        assert client.post(f"/users/{uid}/reset-password", data={"password": password}, follow_redirects=False).status_code == 303
        assert signs_in(password) == "/dashboard" and signs_in(prehash(password)) == "/dashboard"
    for empty in ("", "   ", prehash("")):
        assert client.post(f"/users/{uid}/reset-password", data={"password": empty}).status_code == 400
    # a restart leaves a simple password alone
    with _db() as db:
        boss = db.execute(select(User).where(User.username == "manager")).scalar_one()
        from optiflow.security import hash_password
        old, boss.password_hash = boss.password_hash, hash_password("manager123")
        mine = boss.password_hash
        _upgrade_old_starter_passwords(db)
        assert boss.password_hash == mine
        boss.password_hash = old
        db.commit()


def test_a_deleted_starting_account_stays_deleted_after_a_restart():
    from optiflow.models import User
    from optiflow.seed import seed_if_empty
    client = _admin()
    with _db() as db:
        uid = db.execute(select(User.id).where(User.username == "optometrist")).scalar_one()
    try:
        assert client.post(f"/users/{uid}/delete", follow_redirects=False).status_code == 303
        seed_if_empty()  # what every start of the app runs
        with _db() as db:
            assert db.execute(select(User).where(User.username == "optometrist")).first() is None
            assert db.get(User, uid).active is False
    finally:
        with _db() as db:  # other tests sign in with it
            for u in db.execute(select(User).where(User.username == "optometrist")).scalars():
                db.delete(u)
            db.flush()
            u = db.get(User, uid)
            u.username, u.active = "optometrist", True
            db.commit()
