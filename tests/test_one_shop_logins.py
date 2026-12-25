"""A login tied to one shop sees only that shop, whichever page, list, export or link it opens."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, text

from test_counter_workflows import _admin, _till_open, app
from test_shops import _documents, _fixtures, _tied_to
from test_visit_flow import _db, _login

from optiflow.models import (Customer, CustomerAdvance, Expense, Patient, PurchaseInvoice, PurchaseOrder, Quotation, Sale,
                             SalesOrder, Shop, Transfer, User, Visit, EyeExam, Prescription, LabJob)
from optiflow.services import shop_scope

ROLES = ("cashier", "optometrist", "doctor", "manager", "technician", "accountant", "hr_officer")


def _routes(rs=None):
    for r in app.routes if rs is None else rs:
        if isinstance(r, APIRoute):
            yield r
        elif hasattr(r, "original_router"):
            yield from _routes(r.original_router.routes)
        elif hasattr(r, "routes"):
            yield from _routes(r.routes)


# addresses with a number that is not one shop's record
NOT_A_SHOP_RECORD = (
    "/accounting/export/", "/reports/stock/export", "/hub/", "/shop/", "/track/", "/users/", "/sync/", "/products/",
    "/inventory/barcodes/", "/taxes/", "/freelancers/", "/shops/",
    # the customer's own app: it opens only what belongs to that customer (tests/test_customer_app.py)
    "/app/",
    # head office only: refused to anyone tied to a shop
    "/head-office/")


def test_every_route_that_opens_a_record_is_checked():
    loose = [r.path for r in _routes() if "{" in r.path and not r.path.startswith(NOT_A_SHOP_RECORD)
             and not shop_scope.table_of(r.path, re.findall(r"{(\w+)", r.path))]
    assert loose == []


def test_every_table_that_names_its_shop_is_covered():
    from optiflow.models import Base
    covered = shop_scope.rules()
    assert [t.name for t in Base.metadata.sorted_tables if "shop_id" in t.columns and t.name not in covered] == ["users"]


@pytest.fixture(scope="module")
def theirs():
    """A patient and one of each document in shop 3, none of it known to shop 2."""
    with _till_open(3):
        admin = _admin()
        with _db() as db:
            cust = Customer(name="Zubeida Otherbranch", phone="9555512345", place="Zedtown", active=True, shop_id=3)
            db.add(cust)
            db.commit()
            cid = cust.id
        optom = _fixtures()["optom"]
        r = admin.post("/exams/new", follow_redirects=False, data={
            "customer_id": cid, "patient_id": "0", "od_sphere": "-7.25", "os_sphere": "-7.75", "gender": "f", "place": "Zedtown",
            "optometrist_id": optom, "shop_id": "3"})
        assert r.status_code == 303, r.text
        d = _documents(3)
        with _db() as db:
            db.execute(text("UPDATE sales_orders SET customer_id = :c WHERE id = :o"), {"c": cid, "o": d["order"]})
            db.execute(text("UPDATE sales SET customer_id = :c WHERE id = :o"), {"c": cid, "o": d["credit_sale"]})
            db.commit()
        admin.post("/expenses/new", data={"category": "rent", "amount": "7313.13", "note": "ZEDRENT", "shop_id": "3"})
        admin.post("/lab/jobs", data={"customer_id": cid, "rx_summary": "ZEDLENS", "shop_id": "3"})
        admin.post("/appointments", data={"customer_id": cid, "slot": "2031-02-06T10:00", "shop_id": "3"})
        admin.post("/service/tickets", data={"customer_id": cid, "ticket_type": "repair", "shop_id": "3"})
    with _db() as db:
        def last(m, **kw):
            return db.execute(select(m).filter_by(**kw).order_by(m.id.desc())).scalars().first()
        d["cust"], d["patient"] = cid, last(Patient, customer_id=cid).id
        d["exam"], d["visit"] = last(EyeExam, customer_id=cid).id, last(Visit, customer_id=cid).id
        d["lab"] = last(LabJob, customer_id=cid).id
        d["mrd"] = last(Patient, customer_id=cid).mrd_no
        d["marks"] = ["Zubeida", "9555512345", "Zedtown", "ZEDRENT", "7,313.13", "7313.13", "ZEDLENS", d["mrd"],
                      last(Prescription, customer_id=cid).number,
                      *[db.get(SalesOrder, d[k]).number for k in ("order", "order2")],
                      *[db.get(Sale, d[k]).number for k in ("sale", "credit_sale")],
                      db.get(Quotation, d["quote"]).number, db.get(PurchaseOrder, d["po"]).number,
                      db.get(PurchaseInvoice, d["invoice"]).number]
        # transfers to shop 1, so shop 2 has no part in them
        d["marks"] += [db.get(Transfer, d[k]).number for k in ("outgoing", "incoming")]
        db.execute(text("UPDATE transfers SET to_shop = 1 WHERE id = :i AND to_shop = 2"), {"i": d["outgoing"]})
        db.commit()
    return d


@pytest.mark.parametrize("role", [*ROLES, "admin"])
def test_no_page_shows_another_shops_records(theirs, role):
    """Open every page there is, as each role, and look for shop 3 in it."""
    ctx = _tied_to(2) if role == "admin" else None
    client = ctx.__enter__() if ctx else _login(f"two_{role}", role, 2)
    try:
        opened = 0
        # /sync and the backup are whole-database tools; /shop is the public catalogue
        for path in sorted({r.path for r in _routes() if "GET" in r.methods and "{" not in r.path}):
            if path.startswith(("/sync", "/backup", "/portability", "/logout", "/shop/", "/setup", "/audit", "/snapshot")):
                continue
            for url in (path, f"{path}?shop_id=3&shop=3", f"{path}?q=Zub"):
                r = client.get(url)
                assert r.status_code < 500, (url, r.text[:300])
                if r.status_code == 200:
                    opened += 1
                    seen = [m for m in theirs["marks"] if m in r.text]
                    assert not seen, (role, url, seen)
        for kind in ("trial-balance", "pnl", "balance-sheet", "day-book", "cash-book", "gl", "ageing"):
            r = client.get(f"/accounting/export/{kind}.csv?shop=3")
            assert r.status_code < 500 and not [m for m in theirs["marks"] if m in r.text], kind
        for key in ("sales", "stock", "clinic", "purchase", "finance", "people", "reports", "billing"):
            assert not [m for m in theirs["marks"] if m in client.get(f"/hub/{key}").text]
        assert opened > 30
    finally:
        if ctx:
            ctx.__exit__(None, None, None)


def test_direct_links_to_another_shop_are_refused(theirs):
    d = theirs
    links = [f"/orders/{d['order']}", f"/orders/{d['order']}/edit", f"/orders/{d['order']}/print", f"/orders/{d['order']}/export.xlsx",
             f"/pos/receipt/{d['sale']}", f"/pos/invoice/{d['sale']}", f"/payments/{d['credit_sale']}",
             f"/quotations/{d['quote']}", f"/quotations/{d['quote']}/print", f"/customers/{d['cust']}", f"/customers/{d['cust']}/edit",
             f"/api/customers/{d['cust']}/patients", f"/api/customers/{d['cust']}/prescriptions",
             f"/api/patients/{d['patient']}/last-test", f"/exams/{d['exam']}", f"/exams/{d['exam']}/print", f"/exams/{d['exam']}/result",
             f"/visits/{d['visit']}", f"/advances/{d['advance']}/receipt", f"/counts/{d['count']}",
             f"/purchasing/{d['po']}", f"/purchasing/invoices/{d['invoice']}", f"/transfers/{d['outgoing']}"]
    saves = [f"/customers/{d['cust']}/edit", f"/api/customers/{d['cust']}/patients", f"/exams/{d['exam']}/prescribe",
             f"/visits/{d['visit']}/left", f"/lab/jobs/{d['lab']}/status"]
    with _tied_to(2) as client:
        for url in links:
            assert client.get(url).status_code == 403, url
        for url in saves:
            assert client.post(url, data={"name": "x"}, follow_redirects=False).status_code == 403, url
        assert client.get("/orders/99999999").status_code == 404      # not there at all
    with _tied_to(3) as own:
        for url in links:
            assert own.get(url).status_code == 200, url
    for url in links:
        assert _admin().get(url).status_code == 200, url


def test_totals_count_only_the_shop(theirs):
    with _tied_to(2) as client, _db() as db:
        own = db.execute(select(Sale.id).where(Sale.shop_id == 2)).scalars().all()
        everyone = db.execute(select(Sale.id)).scalars().all()
        page = client.post("/reports/builder/run", data={"dataset": "sales", "agg_fn": "count", "agg_col": "total"})
        assert page.status_code == 200 and len(own) < len(everyone)
        assert re.search(rf">\s*{len(own)}(\.0+)?\s*<", page.text)
        with shop_scope.engine_for(2).connect() as c:
            assert c.execute(text("SELECT count(*) FROM sales")).scalar() == len(own)
            assert c.execute(text("SELECT count(*) FROM expenses WHERE shop_id <> 2")).scalar() == 0


def test_a_patient_of_another_shop_is_found_by_whole_number_and_not_registered_twice(theirs):
    shop_scope._known.clear()
    desk = _login("two_cashier", "cashier", 2)
    assert desk.get("/api/patients/search?q=Zubeida").json() == []
    page = desk.get("/customers?q=Zubeida").text
    assert "search their whole phone number" in page and "{%" not in page
    assert desk.get("/api/patients/search?q=95555123&by=phone").json() == []       # part of a number is not enough
    hit = desk.get("/api/patients/search?q=9555512345&by=phone").json()
    assert [p["customer_id"] for p in hit] == [theirs["cust"]]
    page = desk.get(f"/customers/{theirs['cust']}")
    with _db() as db:
        order_no = db.get(SalesOrder, theirs["order"]).number
        rx_no = db.execute(select(Prescription.number).where(Prescription.customer_id == theirs["cust"])).scalars().first()
    assert page.status_code == 200 and order_no not in page.text and rx_no not in page.text
    r = desk.post("/visits", follow_redirects=False, data={
        "customer_id": theirs["cust"], "patient_id": theirs["patient"], "phone": "9555512345", "name": "Zubeida Otherbranch",
        "gender": "f", "place": "Zedtown", "stage": "test"})
    assert r.status_code == 303, r.text
    shop_scope._known.clear()                          # from now on their own visit keeps them in the list
    assert len(desk.get("/api/patients/search?q=Zubeida").json()) == 1
    with _db() as db:
        assert len(db.execute(select(Customer.id).where(Customer.phone == "9555512345")).all()) == 1
        db.execute(text("DELETE FROM visits WHERE shop_id = 2 AND customer_id = :c"), {"c": theirs["cust"]})
        db.execute(text("DELETE FROM communication_logs WHERE shop_id = 2 AND customer_id = :c"), {"c": theirs["cust"]})
        db.commit()


def test_a_new_patient_belongs_to_the_shop_that_added_them():
    desk = _login("two_cashier", "cashier", 2)
    r = desk.post("/customers/new", follow_redirects=False,
                  data={"name": "Homed Here", "phone": "9444400002", "gender": "m", "place": "Kochi", "credit_limit": "0"})
    assert desk.get(r.headers["location"]).status_code == 200
    assert "Homed Here" in desk.get("/customers").text
    assert "Homed Here" not in _login("three_cashier", "cashier", 3).get("/customers").text
    assert "Homed Here" in _admin().get("/customers").text


def test_logins_are_made_for_one_shop():
    admin = _admin()
    with _db() as db:
        other = db.get(Shop, 2).name
    form = {"username": "shop2cashier", "full_name": "Till Two", "role": "cashier", "shop_id": "2", "password": "t"}
    assert admin.post("/users", data=form, follow_redirects=False).status_code == 303
    with _db() as db:
        u = db.execute(select(User).where(User.username == "shop2cashier")).scalar_one()
        assert (u.role, u.shop_id) == ("cashier", 2)
        uid = u.id
    assert other in admin.get("/users").text
    for role in ("admin", "head_office"):              # these run every shop
        r = admin.post("/users", data={**form, "username": f"shop2{role}", "role": role}, follow_redirects=False)
        assert r.status_code == 200 and "alert error" in r.text
    assert admin.post("/users", data={**form, "username": "everyshop", "shop_id": "all"}, follow_redirects=False).status_code == 303
    admin.post(f"/users/{uid}/shop", data={"shop_id": "3"})
    with _db() as db:
        assert db.get(User, uid).shop_id == 3


def test_the_next_bill_number_counts_every_shops_bills(theirs):
    import re
    from optiflow.services.common import next_number
    with _db() as db:
        due = next_number(db, Sale, "HQ", tag=False)
        assert db.get(Sale, theirs["credit_sale"]).number < due
    with _tied_to(2) as client:
        assert re.search(r'id="posBillNo">([^<]+)<', client.get("/pos").text).group(1) == due
