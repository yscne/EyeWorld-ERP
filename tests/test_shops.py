"""Everything is saved to the picked shop, and a user tied to one shop stays in it."""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from test_counter_workflows import _till_open, _admin, _order, _post_order, _sale, _sell, _stocked_product, app

from optiflow import auth
from optiflow.db import get_sessionmaker
from optiflow.models import (Appointment, Asset, Backorder, Camp, CommunicationLog, ContactLensRx, Doctor,
                             ContactLensSubscription, CreditNote, Customer, CustomerAdvance,
                             CustomerFeedback, Damage, Expense, EyeExam, GRN, InsuranceClaim,
                             InsuranceProvider, JournalEntry, LabJob, MedicalPrescription,
                             MessageLog, MessageTemplate, Payable, PettyCashTxn, Prescription,
                             PurchaseInvoice, PurchaseOrder, Quotation, Receivable, SalesOrder,
                             SalesOrderLine, ServiceTicket, Shop, StockCount, StockMove,
                             Transfer, User, Voucher)
from optiflow.services import purchasing
from optiflow.services.common import stock_on_hand


def _rows(stmt):
    with get_sessionmaker("main")() as db:
        return db.execute(stmt).scalars().all()


def _last(model):
    with get_sessionmaker("main")() as db:
        return db.execute(select(model).order_by(model.id.desc()).limit(1)).scalar_one_or_none()


def _count(model) -> int:
    return _rows(select(func.count(model.id)))[0]


@contextmanager
def _tied_to(shop_id: int):
    """A signed-in account that may open every page but only works in one shop."""
    with get_sessionmaker("main")() as db:
        u = User(username=f"tied{shop_id}.{datetime.utcnow():%H%M%S%f}", role="admin", shop_id=shop_id,
                 password_hash="-", active=True, must_change_password=False)
        db.add(u)
        db.commit()
        uid, token = u.id, auth.store.create(u)
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, token)
    try:
        yield client
    finally:
        with get_sessionmaker("main")() as db:
            db.get(User, uid).active = False
            db.commit()


def _fixtures() -> dict:
    with get_sessionmaker("main")() as db:
        cust = db.execute(select(Customer).where(Customer.phone == "9111100000")).scalar_one_or_none()
        if not cust:
            cust = Customer(name="Shop Test Customer", phone="9111100000", active=True)
            db.add_all([cust, MessageTemplate(code="shoptest", name="Shop test", body="Hi {name}")])
        prov = db.execute(select(InsuranceProvider).limit(1)).scalar_one_or_none()
        if not prov:
            prov = InsuranceProvider(name="Shop Test Insurance", coverage_pct=0.5)
            db.add(prov)
        optom = db.execute(select(Doctor).where(Doctor.speciality == "optometrist")).scalars().first()
        if not optom:
            optom = Doctor(name="Shop Test Optometrist", speciality="optometrist", active=True)
            db.add(optom)
        db.commit()
        return {"cust": cust.id, "prov": prov.id, "optom": str(optom.id)}


def _creates(f: dict) -> list[tuple]:
    """(route, form, model): every form that saves something new to the picked shop."""
    c = {"customer_id": f["cust"]}
    exam = {**c, "od_sphere": "-1", "place": "Kochi", "birth_date": "01/01/1990", "gender": "m",
            "optometrist_id": f["optom"]}
    voucher = {"kind": "receipt", "mode": "cash", "amount": "50", "counter": json.dumps([{"account": "4100", "amount": 50}])}
    return [
        ("/expenses/new", {"category": "rent", "amount": "115"}, Expense),
        ("/petty/topup", {"amount": "500"}, PettyCashTxn),
        ("/petty/spend", {"amount": "20", "category": "tea"}, PettyCashTxn),
        ("/vouchers/new", voucher, Voucher),
        ("/advances", {**c, "amount": "30"}, CustomerAdvance),
        ("/advances/add", {**c, "amount": "40"}, CustomerAdvance),
        ("/assets", {"name": "Test lensmeter", "cost": "900"}, Asset),
        ("/clinic/quick", exam, EyeExam),
        ("/exams/new", exam, EyeExam),
        ("/prescriptions/new", {**c, "item_name": "Eye drops", "item_kind": "medicine"}, MedicalPrescription),
        (f"/customers/{f['cust']}/prescription", {"right_sphere": "-1"}, Prescription),
        (f"/customers/{f['cust']}/clrx", {"od_brand": "Test"}, ContactLensRx),
        ("/service/tickets", {**c, "ticket_type": "repair"}, ServiceTicket),
        ("/lab/jobs", {**c, "rx_summary": "R -1"}, LabJob),
        ("/insurance/claims", {**c, "provider_id": f["prov"], "billed": "100"}, InsuranceClaim),
        ("/appointments", {**c, "slot": "2031-01-06T10:00"}, Appointment),
        ("/subscriptions", {**c, "product_id": "1"}, ContactLensSubscription),
        ("/camps", {"name": "Shop camp", "start_date": "06/01/2031"}, Camp),
        ("/feedback", {**c, "rating": "5"}, CustomerFeedback),
        ("/messages/send", {**c, "template_code": "shoptest"}, MessageLog),
        ("/counts/new", {}, StockCount),
        ("/quotations", {"note": "shop limit quote"}, Quotation),
        ("/purchasing/new", {"supplier_id": "1", "lines": json.dumps([{"product_id": 1, "qty": 1, "unit_cost": 5}])}, PurchaseOrder),
        ("/purchasing/invoices/new", {"supplier_id": "1", "supplier_inv_no": "FREE-BILL",
                                      "lines": json.dumps([{"product_id": 1, "qty": 1, "unit_cost": 5}])}, PurchaseInvoice),
    ]


def _post(client, url, data=None) -> int:
    data = dict(data or {})
    if "supplier_inv_no" in data:                 # a supplier's bill number is accepted once
        data["supplier_inv_no"] += f"-{datetime.utcnow():%H%M%S%f}"
    return client.post(url, data=data, follow_redirects=False).status_code


@_till_open(2)
@_till_open(3)
def test_new_records_are_saved_to_the_picked_shop():
    client = _admin()
    for url, form, model in _creates(_fixtures()):
        before = _count(model)
        assert _post(client, url, {**form, "shop_id": "3"}) == 303, url
        assert _count(model) == before + 1 and _last(model).shop_id == 3, url
        client.cookies.set("of_shop", "2")            # no shop on the form: the one last picked here
        assert _post(client, url, form) == 303 and _last(model).shop_id == 2, url
        client.cookies.delete("of_shop")
    assert _last(CommunicationLog).shop_id == 2


@_till_open(3)
def test_money_is_posted_to_the_picked_shop():
    client = _admin()
    f = _fixtures()
    for url, form, model in _creates(f)[:7]:
        before = _last(JournalEntry).id
        assert _post(client, url, {**form, "shop_id": "3"}) == 303, url
        assert set(_rows(select(JournalEntry.shop_id).where(JournalEntry.id > before))) == {3}, url


def test_petty_cash_balance_is_per_shop():
    client = _admin()

    def shown(shop):
        client.cookies.set("of_shop", shop)
        page = client.get("/expenses").text
        assert page.count(f'class="shop-field" value="{shop}"') == 2
        return float(page.split('id="pettyBal">')[1].split("<")[0].replace(",", ""))
    one, two = shown("1"), shown("2")
    _post(client, "/petty/topup", {"amount": "321.5", "shop_id": "2"})
    assert (shown("1"), shown("2")) == (one, two + 321.5)


def test_every_form_shows_the_shop_it_saves_to():
    client = _admin()
    client.cookies.set("of_shop", "3")
    cid = _fixtures()["cust"]
    pages = ["/expenses", "/vouchers/new", "/advances", "/assets", "/clinic/quick", "/exams/new",
             "/prescriptions/new", f"/customers/{cid}", "/service/tickets", "/lab/jobs", "/insurance",
             "/appointments", "/appointments/day", "/subscriptions", "/camps", "/feedback", "/messages",
             "/counts", "/quotations/new", "/purchasing/new", "/purchasing/invoices/new", "/transfers/new", "/reorder"]
    for page in pages:
        r = client.get(page)
        assert r.status_code == 200 and ('<option value="3" selected>' in r.text), page
    with _tied_to(2) as tied:
        tied.cookies.set("of_shop", "3")
        for page in pages:
            r = tied.get(page)
            assert r.status_code == 200, page
            own = r.text.count('name="shop_id" value="2"') + r.text.count('<option value="2" selected>')
            # a customer's card needs no field: the server already knows the only possible shop
            assert own or page in (f"/customers/{cid}", "/reorder"), page
            assert '<option value="3" selected>' not in r.text, page


@_till_open(2)
def test_user_tied_to_one_shop_saves_only_there():
    f = _fixtures()
    with _tied_to(2) as client:
        client.cookies.set("of_shop", "3")
        for url, form, model in _creates(f):
            before = _count(model)
            assert _post(client, url, {**form, "shop_id": "3"}) == 403, url
            assert _count(model) == before, url
            assert _post(client, url, form) == 303, url
            assert _last(model).shop_id == 2, url


def _documents(shop_id: int) -> dict:
    """One of each document in a shop, made by an admin."""
    client = _admin()
    cust = _fixtures()["cust"]
    pid = _stocked_product(f"DOC-{shop_id}-{datetime.utcnow():%H%M%S%f}", shop_id, 20)
    shop = str(shop_id)
    d = {"pid": pid}
    order = _order(_post_order(client, shop_id=shop, customer_id=cust,
                               lines=json.dumps([{"product_id": pid, "qty": 2, "unit_price": 100}])))
    d["order"], d["line"] = order.id, _rows(select(SalesOrderLine.id).where(SalesOrderLine.order_id == order.id))[0]
    d["order2"] = _order(_post_order(client, shop_id=shop, customer_id=cust)).id
    d["sale"] = _sale(_sell(client, pid, shop_id=shop_id)).id
    d["credit_sale"] = _sale(_sell(client, pid, shop_id=shop_id, customer_id=cust,
                                   payments=[{"method": "credit", "amount": 100}])).id
    with _till_open(shop_id):
        assert _post(client, "/advances", {"customer_id": cust, "amount": "25", "shop_id": shop}) == 303
    d["advance"] = _last(CustomerAdvance).id
    _post(client, "/inventory/damages", {"product_id": pid, "qty": "1", "reason": "broken",
                                         "note": "dropped while cleaning", "shop_id": shop})
    d["damage"] = _last(Damage).id
    _post(client, "/counts/new", {"shop_id": shop})
    d["count"] = _last(StockCount).id
    _post(client, "/quotations", {"shop_id": shop, "customer_id": cust, "product_id": pid, "qty": "1", "price": "100"})
    d["quote"] = _last(Quotation).id
    _post(client, "/assets", {"name": "Guarded asset", "cost": "100", "shop_id": shop})
    d["asset"] = _last(Asset).id
    with get_sessionmaker("main")() as db:
        lines = [{"product_id": pid, "qty": 3, "unit_cost": 40}]
        po = purchasing.create_po(db, shop_id=shop_id, supplier_id=1, user_id=1, lines=lines)
        got = purchasing.create_po(db, shop_id=shop_id, supplier_id=1, user_id=1, lines=lines)
        grn = purchasing.receive_grn(db, po_id=got.id, supplier_id=1, shop_id=shop_id,
                                     lines=[{"product_id": pid, "qty": 3, "unit_cost": 40}], landed_cost=0)
        bo = Backorder(number=f"BO-T{pid}", shop_id=shop_id, sale_id=d["sale"], sale_line_id=0, product_id=pid, qty=1)
        db.add(bo)
        db.commit()
        d["po"], d["grn"], d["backorder"] = po.id, grn.id, bo.id
        d["payable"] = db.execute(select(Payable.id).where(Payable.grn_id == grn.id)).scalar_one()
        d["receivable"] = db.execute(select(Receivable.id).where(Receivable.sale_id == d["credit_sale"])).scalar_one_or_none()
    bill = json.dumps([{"product_id": pid, "qty": 1, "unit_cost": 40}])
    _post(client, "/purchasing/invoices/new", {"supplier_id": "1", "shop_id": shop, "supplier_inv_no": f"B{pid}", "lines": bill})
    d["invoice"] = _last(PurchaseInvoice).id
    other = "1" if shop != "1" else "2"
    _post(client, "/transfers/new", {"from_shop": shop, "to_shop": other, "lines": json.dumps([{"product_id": pid, "qty": 1}])})
    d["outgoing"] = _last(Transfer).id
    back = _stocked_product(f"BACK-{pid}", int(other), 5)
    _post(client, "/transfers/new", {"from_shop": other, "to_shop": shop, "lines": json.dumps([{"product_id": back, "qty": 2}])})
    d["incoming"], d["back"] = _last(Transfer).id, back
    return d


def _actions(d: dict) -> list[tuple]:
    """(route, form): every button that changes an existing document's stock or money."""
    got = json.dumps([{"product_id": d["pid"], "qty": 1, "unit_cost": 40}])
    acts = [
        (f"/advances/{d['advance']}/refund", {}),            # before a delivery uses it up
        (f"/orders/{d['order']}/collect", {"amount": "10"}),
        ("/advances/add", {"order_id": d["order"], "customer_id": _fixtures()["cust"], "amount": "10"}),
        (f"/orders/{d['order']}/deliver", {f"deliver_{d['line']}": "1"}),
        (f"/orders/{d['order2']}/cancel", {}),
        (f"/pos/refund/{d['sale']}", {}),
        ("/credit-notes", {"sale_id": d["credit_sale"], "total": "5", "reason": "wrong lens delivered"}),
        (f"/payments/{d['credit_sale']}", {"amount": "10", "method": "cash"}),
        (f"/inventory/damages/{d['damage']}/recover", {}),
        (f"/counts/{d['count']}/save", {f"qty_{d['pid']}": "9"}),
        (f"/counts/{d['count']}/post", {}),
        ("/quotations", {"id": d["quote"], "note": "changed", "product_id": d["pid"], "qty": "1", "price": "100"}),
        (f"/orders/convert/{d['quote']}", {}),
        (f"/assets/{d['asset']}/maintain", {"description": "service", "cost": "10"}),
        (f"/assets/{d['asset']}/dispose", {"value": "10"}),
        (f"/backorders/{d['backorder']}/cancel", {}),        # before the goods arrive and fill it
        (f"/purchasing/grn/{d['po']}", {"lines": got}),
        ("/purchasing/invoices/new", {"supplier_id": "1", "grn_id": d["grn"], "supplier_inv_no": "X1", "lines": got}),
        (f"/purchasing/invoices/{d['invoice']}/pay", {"amount": "5", "method": "bank"}),
        (f"/accounting/payables/{d['payable']}/pay", {"amount": "5"}),
        (f"/transfers/{d['incoming']}/receive", {}),
    ]
    if d["receivable"]:
        acts.append((f"/accounting/receivables/{d['receivable']}/pay", {"amount": "5"}))
    return acts


def test_user_tied_to_one_shop_cannot_change_another_shops_documents():
    theirs = _documents(3)
    with get_sessionmaker("main")() as db:
        before = (db.scalar(select(func.count(StockMove.id))), db.scalar(select(func.count(JournalEntry.id))))
    with _tied_to(2) as client:
        for url, form in _actions(theirs) + [
                (f"/quotations/{theirs['quote']}/convert", {}), (f"/quotations/{theirs['quote']}/status", {"status": "lost"}),
                (f"/inventory/damages/{theirs['damage']}/writeoff", {}),
                (f"/purchasing/invoices/{theirs['invoice']}/cancel", {}),
                (f"/orders/{theirs['order']}/procure", {}),
                (f"/transfers/{theirs['outgoing']}/receive", {})]:
            assert _post(client, url, form) == 403, url
        for page in (f"/purchasing/grn/{theirs['po']}", f"/purchasing/invoices/new?grn_id={theirs['grn']}",
                     f"/orders/{theirs['order']}/procure"):
            assert client.get(page).status_code == 403, page
        # still readable, without the buttons
        for page, button in ((f"/orders/{theirs['order']}", "/deliver"), (f"/pos/receipt/{theirs['sale']}", "/pos/refund/"),
                             (f"/counts/{theirs['count']}", "Post count"), (f"/quotations/{theirs['quote']}", "Save Quotation"),
                             (f"/purchasing/{theirs['po']}", "/purchasing/grn/"), (f"/payments/{theirs['credit_sale']}", "Record Payment"),
                             (f"/purchasing/invoices/{theirs['invoice']}", "Record Payment")):
            r = client.get(page)
            assert r.status_code == 200 and button not in r.text, page
            assert button in _admin().get(page).text, page
        client.post("/backorders/create-pos")
    with get_sessionmaker("main")() as db:
        after = (db.scalar(select(func.count(StockMove.id))), db.scalar(select(func.count(JournalEntry.id))))
        assert after == before
        assert db.get(Backorder, theirs["backorder"]).status == "open"
        assert db.get(SalesOrder, theirs["order2"]).status == "open"


@_till_open(2)
def test_user_tied_to_one_shop_works_normally_in_it():
    mine = _documents(2)
    assert mine["receivable"]
    with _tied_to(2) as client:
        for url, form in _actions(mine):
            before = _last(JournalEntry).id
            assert _post(client, url, form) == 303, url
            assert set(_rows(select(JournalEntry.shop_id).where(JournalEntry.id > before))) <= {2}, url
        assert _last(GRN).shop_id == 2
        for page in ("/orders", f"/orders/{mine['order']}", "/transfers", "/backorders", "/credit-notes/new"):
            assert client.get(page).status_code == 200, page


def test_transfer_leaves_the_users_shop_and_is_received_at_the_other():
    pid = _stocked_product("MOVE-1", 2, 5)
    line = {"lines": json.dumps([{"product_id": pid, "qty": 2}])}
    with _tied_to(2) as client:
        assert _post(client, "/transfers/new", {"from_shop": "3", "to_shop": "2", **line}) == 403
        for bad in ("2", "", "999", "abc"):
            assert _post(client, "/transfers/new", {"from_shop": "2", "to_shop": bad, **line}) == 400, bad
        assert _post(client, "/transfers/new", {"from_shop": "2", "to_shop": "3", **line}) == 303
        tid = _last(Transfer).id
        assert f"/transfers/{tid}#receive" not in client.get("/transfers").text
        assert _post(client, f"/transfers/{tid}/receive") == 403
    with _tied_to(3) as client:
        assert f"/transfers/{tid}#receive" in client.get("/transfers").text
        assert _post(client, f"/transfers/{tid}/receive") == 303
    with get_sessionmaker("main")() as db:
        assert (stock_on_hand(db, pid, 2), stock_on_hand(db, pid, 3)) == (3, 2)


def test_diary_shows_one_shops_bookings_and_where_a_doctor_is_busy():
    client = _admin()
    c = {"customer_id": _fixtures()["cust"], "slot": "2031-02-03T10:00"}
    for shop in ("2", "3"):                                  # same time, no doctor, two shops
        assert _post(client, "/appointments", {**c, "shop_id": shop}) == 303
    assert _post(client, "/appointments", {**c, "slot": "2031-02-03T11:00", "doctor_id": "1", "shop_id": "3"}) == 303
    with get_sessionmaker("main")() as db:
        shop3 = db.get(Shop, 3).name

    def diary(shop):
        client.cookies.set("of_shop", shop)
        return client.get("/appointments/day?date=2031-02-03").text
    here, there, elsewhere = diary("2"), diary("3"), diary("1")
    assert "2 booked" in here and f"at {shop3}" in here      # own booking + the doctor's other shop
    assert "2 booked" in there and f"at {shop3}" not in there
    assert "1 booked" in elsewhere


def test_website_booking_goes_to_the_chosen_shop():
    site = TestClient(app)
    form = {"name": "Web Visitor", "phone": "9222200000", "when": "2031-03-04T10:00", "service": "Eye Exam"}
    before = _count(Appointment)
    assert "Choose a shop" in site.get("/shop/book").text
    for bad in ("", "999"):
        assert "Please choose the shop" in site.post("/shop/book", data={**form, "shop_id": bad}).text
    assert _count(Appointment) == before
    assert _post(site, "/shop/book", {**form, "shop_id": "3"}) == 303
    assert _last(Appointment).shop_id == 3
