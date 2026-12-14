"""The whole way of a patient and its money: MRD, test, doctor, order, advance,
final payment; plus order numbers, item types, discount limits, tax codes,
head office references and goods given back."""
from __future__ import annotations

import json

from sqlalchemy import func, select

from fastapi.testclient import TestClient

from optiflow import auth
from optiflow.db import get_sessionmaker
from optiflow.main import app
from optiflow.models import (ApprovalRequest, Category, Customer, EyeExam, JournalLine, MaterialReturn, Patient, Payable,
                             Prescription, Product, PurchaseOrder, Sale, SaleLine, SalesOrder, SalesOrderLine, Shop,
                             Staff, StockRequest, StockRequestLine, Supplier, User, Visit)
from optiflow.services import numbering, returns as ret_svc
from optiflow.services.common import stock_on_hand
from test_counter_workflows import _till_open, _admin, _order, _post_order, _stocked_product
from test_head_office import _head_office


def _db():
    return get_sessionmaker("main")()


def _login(username: str, role: str, shop_id: int = 1) -> TestClient:
    with _db() as db:
        u = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
        if not u:
            u = User(username=username, full_name=username.title(), role=role, shop_id=shop_id,
                     password_hash="x", active=True, must_change_password=False)
            db.add(u)
            db.commit()
        token = auth.store.create(u)
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, token)
    return client


def _staff(name: str, role: str) -> int:
    with _db() as db:
        s = Staff(name=name, role=role, shop_id=1, active=True)
        db.add(s)
        db.commit()
        return s.id


def _line(pid, price=100.0, qty=1, **kw):
    return {"product_id": pid, "qty": qty, "unit_price": price, **kw}


def _visit(client, phone: str, name: str, **kw) -> int:
    if "customer_id" not in kw:  # a new patient comes with their details
        kw = {"birth_date": "01/01/1990", "gender": "f", "place": "Kochi", **kw}
    r = client.post("/visits", data={"shop_id": "1", "phone": phone, "name": name, **kw}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return int(r.headers["location"].split("/")[2])


@_till_open(1)
def test_a_patient_goes_from_registration_to_full_payment():
    client = _admin()
    vid = _visit(client, "9811100001", "Flow Patient", birth_date="05/06/1990", gender="f", reason="Blurred")
    with _db() as db:
        v = db.get(Visit, vid)
        patient = db.get(Patient, v.patient_id)
        assert v.stage == "test" and v.token >= 1 and patient.mrd_no.startswith("MRD-") and patient.gender == "f"
        cid, pid = v.customer_id, v.patient_id
    assert client.post("/visits", data={"shop_id": "1", "customer_id": str(cid), "patient_id": str(pid)}).status_code == 409
    # a CYL needs an axis; values out of range are refused
    assert client.post(f"/visits/{vid}/test", data={"od_sphere": "-1", "od_cylinder": "-0.5"}).status_code == 409
    assert client.post(f"/visits/{vid}/test", data={"od_sphere": "-99"}).status_code == 409
    assert client.post(f"/visits/{vid}/test", data={
        "od_sphere": "-1.25", "od_cylinder": "-0.5", "od_axis": "90", "os_sphere": "-1", "pd_distance": "62",
        "od_va": "6/9"}).status_code == 200
    with _db() as db:
        v = db.get(Visit, vid)
        rx = db.get(Prescription, v.prescription_id)
        assert v.stage == "doctor" and rx.number.startswith("PRX-") and rx.patient_id == pid
        assert (rx.right_sphere, rx.right_axis, rx.left_sphere, rx.pd) == (-1.25, 90, -1.0, 62)
        number = rx.number
    page = client.get(f"/visits/{vid}").text
    assert number in page and "-1.25" in page
    assert client.post(f"/visits/{vid}/doctor", data={
        "diagnosis": "Myopia", "advice": "Full time wear", "od_sphere": "-1.5", "od_cylinder": "-0.5", "od_axis": "90",
        "os_sphere": "-1", "pd_distance": "62"}).status_code == 200
    with _db() as db:
        v = db.get(Visit, vid)
        assert v.stage == "shop" and db.get(Prescription, v.prescription_id).right_sphere == -1.5
        assert db.get(EyeExam, v.exam_id).od_sphere == -1.25      # what was measured is kept
        rx_id, exam_id = v.prescription_id, v.exam_id
    printed = client.get(f"/exams/{exam_id}/print").text
    assert "-1.50" in printed and "Myopia" in printed and number in printed
    form = client.get(f"/orders/new?customer_id={cid}&patient_id={pid}&prescription_id={rx_id}")
    assert form.status_code == 200
    lens = _stocked_product("FLOW-LENS", 1, 4, kind="lens")
    order = _order(_post_order(client, customer_id=str(cid), patient_id=str(pid), prescription_id=str(rx_id),
                               lines=json.dumps([_line(lens, rx_eye="od", rx_sph=-1.5)])))
    with _db() as db:
        assert (db.get(Visit, vid).stage, db.get(Visit, vid).order_id) == ("ordered", order.id)
    assert client.get("/visits").status_code == 200
    r = client.post(f"/orders/{order.id}/collect", data={"amount": "40", "method": "cash"}, follow_redirects=False)
    assert r.status_code in (200, 303), r.text[:300]
    with _db() as db:
        line = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars().one()
    r = client.post(f"/orders/{order.id}/deliver", data={f"deliver_{line.id}": "1"}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    with _db() as db:
        v = db.get(Visit, vid)
        assert v.stage == "done" and v.closed_at
        sale = db.execute(select(Sale).where(Sale.order_id == order.id)).scalar_one()
    bill = client.get(f"/pos/invoice/{sale.id}").text
    assert "9001" in bill and order.number in bill and "CGST" in bill
    receipt = client.get(f"/pos/receipt/{sale.id}").text
    assert "9001" in receipt and "CGST" in receipt


def test_a_cancelled_order_sends_the_visit_back_to_the_shop():
    client = _admin()
    vid = _visit(client, "9811100002", "Cancel Patient", stage="shop")
    with _db() as db:
        v = db.get(Visit, vid)
        cid, pid = v.customer_id, v.patient_id
    item = _stocked_product("FLOW-CANCEL", 1, 4)
    order = _order(_post_order(client, customer_id=str(cid), patient_id=str(pid), lines=json.dumps([_line(item)])))
    client.post(f"/orders/{order.id}/cancel")
    with _db() as db:
        v = db.get(Visit, vid)
        assert (v.stage, v.order_id) == ("shop", None)


def test_cashier_registers_but_does_not_record_the_test():
    client = _login("flowcash", "cashier")
    vid = _visit(client, "9811100003", "Cash Patient")
    assert client.get(f"/visits/{vid}").status_code == 200
    assert client.post(f"/visits/{vid}/test", data={"od_sphere": "1"}).status_code == 403
    client = _login("flowopt", "optometrist")
    assert client.post(f"/visits/{vid}/test", data={"od_sphere": "1"}).status_code == 200


def test_mrd_numbers_are_unique_and_everyone_has_one():
    client = _admin()
    _visit(client, "9811100004", "Parent One")
    with _db() as db:
        cust = db.execute(select(Customer).where(Customer.phone == "9811100004")).scalar_one()
    r = client.post("/visits", data={"shop_id": "1", "customer_id": str(cust.id), "patient_id": "new", "name": "Child One",
                                     "relation": "child", "birth_date": "01/01/2015", "gender": "m"})
    assert r.status_code == 200
    with _db() as db:
        nos = list(db.execute(select(Patient.mrd_no)).scalars())
        assert len(nos) == len(set(nos)) and all(nos)
        mrd = db.execute(select(Patient.mrd_no).where(Patient.name == "Child One")).scalar_one()
    assert [c["name"] for c in client.get("/api/customers/search", params={"q": mrd}).json()] == ["Parent One"]


def test_order_ids_start_with_the_shop():
    client = _admin()
    item = _stocked_product("FLOW-NUM", 1, 9)
    with _db() as db:
        one, two = db.get(Shop, 1), db.get(Shop, 2)
        p1, p2 = numbering.shop_prefix(db, 1), numbering.shop_prefix(db, 2)
        db.commit()
    assert p1 != p2
    a = _order(_post_order(client, lines=json.dumps([_line(item)])))
    b = _order(_post_order(client, shop_id="2", lines=json.dumps([_line(item)])))
    c = _order(_post_order(client, lines=json.dumps([_line(item)])))
    assert a.number.startswith(p1 + "-") and b.number.startswith(p2 + "-")
    assert int(c.number.split("-")[-1]) == int(a.number.split("-")[-1]) + 1


def test_frames_keep_no_eye_or_power():
    client = _admin()
    frame = _stocked_product("FLOW-FRAME", 1, 4)
    order = _order(_post_order(client, lines=json.dumps([_line(frame, rx_eye="od", rx_sph=-2)])))
    with _db() as db:
        ln = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars().one()
        assert not ln.rx_eye and ln.rx_sph is None and ln.hsn_code == "9003"


def test_discount_limits_by_role():
    item = _stocked_product("FLOW-DISC", 1, 50)
    give = lambda pct: _post_order(client, lines=json.dumps([_line(item, discount=pct)]))  # noqa: E731
    state = lambda o: _db().get(SalesOrder, o.id).disc_state  # noqa: E731
    client = _login("flowcash", "cashier")
    assert state(_order(give(5))) in ("", "ok")
    eight, twelve = _order(give(8)), _order(give(12))
    assert state(eight) == state(twelve) == "pending"
    with _db() as db:
        ids = sorted(db.execute(select(ApprovalRequest.id).order_by(ApprovalRequest.id.desc()).limit(2)).scalars())
        ln = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == eight.id)).scalars().one()
    r = client.post(f"/orders/{eight.id}/deliver", data={f"deliver_{ln.id}": "1"})
    assert r.status_code in (400, 409)
    assert client.post(f"/approvals/{ids[0]}/decide", data={"decision": "approved"}).status_code == 403
    client = _login("flowmgr", "manager")
    assert state(_order(give(10))) in ("", "ok")
    client.post(f"/approvals/{ids[0]}/decide", data={"decision": "approved"})
    assert state(eight) == "approved"
    assert client.post(f"/approvals/{ids[1]}/decide", data={"decision": "approved"}).status_code == 403
    client = _admin()
    client.post(f"/approvals/{ids[1]}/decide", data={"decision": "approved"})
    assert state(twelve) == "approved"


def test_merging_two_accounts_keeps_both_mrd_numbers():
    client = _admin()
    keep, drop = _visit(client, "9811100011", "Same Person"), _visit(client, "9811100012", "Same Persn")
    with _db() as db:
        a, b = db.get(Visit, keep), db.get(Visit, drop)
        mrds = {db.get(Patient, v.patient_id).mrd_no for v in (a, b)}
    client.post("/customers/merge", data={"keep_id": str(a.customer_id), "drop_id": str(b.customer_id)})
    people = client.get(f"/api/customers/{a.customer_id}/patients").json()["patients"]
    assert {p["mrd"] for p in people} == mrds


def test_till_discount_needs_the_manager():
    item = _stocked_product("FLOW-TILL", 1, 50)
    client = _admin()
    client.post("/pos/shift/open", data={"shop_id": "1", "opening_cash": "0"})
    pay = {"shop_id": 1, "items": [{"product_id": item, "qty": 1, "unit_price": 100, "discount": 0}], "discount": 8,
           "payments": [{"method": "cash", "amount": 500}]}
    ask = {k: pay[k] for k in ("shop_id", "items", "discount")}
    client = _login("flowcash", "cashier")
    r = client.post("/pos/checkout", data={"cart": json.dumps(pay)})
    assert r.status_code == 403
    got = client.post("/api/pos/discount-approval", json=ask).json()
    assert got["status"] == "pending"
    client = _login("flowmgr", "manager")
    client.post(f"/approvals/{got['id']}/decide", data={"decision": "approved"})
    client = _login("flowcash", "cashier")
    assert client.get(f"/api/pos/discount-approval/{got['id']}").json()["status"] == "approved"
    seller, helper = _staff("Till Seller", "sales"), _staff("Till Consultant", "consultant")
    r = client.post("/pos/checkout", data={"cart": json.dumps({**pay, "seller_id": seller, "consultant_id": helper})})
    assert r.status_code == 200, r.text[:300]
    with _db() as db:
        sale = db.execute(select(Sale).order_by(Sale.id.desc()).limit(1)).scalar_one()
        assert (sale.seller_id, sale.consultant_id) == (seller, helper)
        assert db.execute(select(SaleLine.hsn_code).where(SaleLine.sale_id == sale.id)).scalar() == "9003"
    assert "Till Consultant" in client.get(f"/pos/receipt/{sale.id}").text
    # an approval is used once
    assert client.post("/pos/checkout", data={"cart": json.dumps(pay)}).status_code == 403


def test_tax_page_is_admin_only_and_rates_reach_products():
    client = _login("flowmgr", "manager")
    assert client.get("/tax-categories").status_code in (302, 303, 403)
    client = _admin()
    page = client.get("/tax-categories")
    assert page.status_code == 200 and "9003" in page.text and "GSTIN" in page.text
    with _db() as db:
        names = set(db.execute(select(Category.name).where(Category.kind != "")).scalars())
    assert {"Frames", "Sunglasses", "Lenses", "Contact Lenses", "Accessories"} <= names


def _received(sku: str, kind: str = "frame") -> tuple[int, int]:
    """A head office purchase that arrived at shop 1: (request id, product id)."""
    from optiflow.services import stock_requests as req_svc
    pid = _stocked_product(sku, 1, 0, kind=kind)
    with _db() as db:
        sup = db.execute(select(Supplier).limit(1)).scalar_one()
        req = req_svc.create_request(db, shop_id=1, user_id=1, lines=[{"product_id": pid, "qty": 3}])
        db.commit()
        rid, sup_id = req.id, sup.id
    client = _head_office()
    with _db() as db:
        line = db.execute(select(StockRequestLine).where(StockRequestLine.request_id == rid)).scalars().one()
    r = client.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(sup_id), f"cost_{line.id}": "40",
                                                       f"qty_{line.id}": "3"}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    with _db() as db:
        req = db.get(StockRequest, rid)
        assert req.ref_no.startswith("HO-") and db.get(PurchaseOrder, req.po_id).ref_no == req.ref_no
        from ho_helpers import through_ho
        through_ho(db, req)
        db.commit()
    return rid, pid


def test_reference_number_lookup_stays_in_the_shop():
    rid, _ = _received("FLOW-REF")
    with _db() as db:
        ref, number = db.get(StockRequest, rid).ref_no, db.get(StockRequest, rid).number
    client = _login("flowcash", "cashier")
    assert number in client.get("/stock-requests", params={"ref": ref.lower()}).text
    client = _login("flowother", "cashier", shop_id=2)
    assert number not in client.get("/stock-requests", params={"ref": ref}).text


def test_damaged_goods_go_back_to_the_supplier_and_are_replaced():
    rid, pid = _received("FLOW-RET")
    client = _login("flowcash", "cashier")
    assert client.get(f"/returns/new?request_id={rid}").status_code == 200
    with _db() as db:
        line = db.execute(select(StockRequestLine).where(StockRequestLine.request_id == rid)).scalars().one()
        po_id = db.get(StockRequest, rid).po_id
    body = {"line_id": str(line.id), "qty": "2", "reason": "transit", "wants": "replace"}
    assert client.post("/returns/new", data={**body, "qty": "4"}).status_code == 409
    assert client.post("/returns/new", data={**body, "reason": "nonsense"}).status_code == 409
    assert client.post("/returns/new", data=body).status_code == 200
    assert client.post("/returns/new", data=body).status_code == 409       # only one is left
    with _db() as db:
        ret = db.execute(select(MaterialReturn).order_by(MaterialReturn.id.desc()).limit(1)).scalar_one()
        assert stock_on_hand(db, pid, 1) == 3                              # still in the shop
        owed = db.execute(select(func.sum(Payable.amount))).scalar()
    assert client.post(f"/returns/{ret.id}/accept", data={"outcome": "supplier"}).status_code == 403
    client = _head_office()
    assert client.get("/returns").status_code == 200
    r = client.post(f"/returns/{ret.id}/accept", data={"outcome": "supplier", "replace": "on"})
    assert r.status_code == 200, r.text[:300]
    with _db() as db:
        ret = db.get(MaterialReturn, ret.id)
        assert (ret.status, ret.outcome, ret.po_id) == ("accepted", "supplier", po_id)
        assert stock_on_hand(db, pid, 1) == 1
        assert round(owed - db.execute(select(func.sum(Payable.amount))).scalar(), 2) == 80
        new = db.get(StockRequest, ret.replacement_id)
        assert new.status in ("pending", "ordering") and new.shop_id == 1
        dr, cr = db.execute(select(func.sum(JournalLine.debit), func.sum(JournalLine.credit))).one()
        assert abs(dr - cr) < 0.01
    assert client.post(f"/returns/{ret.id}/accept", data={"outcome": "supplier"}).status_code == 409


def test_refused_return_keeps_the_stock_and_needs_a_reason():
    rid, pid = _received("FLOW-REFUSE")
    client = _admin()
    with _db() as db:
        line = db.execute(select(StockRequestLine).where(StockRequestLine.request_id == rid)).scalars().one()
    client.post("/returns/new", data={"line_id": str(line.id), "qty": "1", "reason": "cancelled", "wants": "credit"})
    with _db() as db:
        ret = db.execute(select(MaterialReturn).order_by(MaterialReturn.id.desc()).limit(1)).scalar_one()
    assert client.post(f"/returns/{ret.id}/reject", data={"reply": ""}).status_code == 409
    assert client.post(f"/returns/{ret.id}/reject", data={"reply": "Sell it in the shop"}).status_code == 200
    with _db() as db:
        assert db.get(MaterialReturn, ret.id).status == "rejected" and stock_on_hand(db, pid, 1) == 3
        assert ret_svc.given_back(db, line.id) == 0
