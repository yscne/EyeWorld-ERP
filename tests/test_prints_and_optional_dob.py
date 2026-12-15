"""Date of birth is optional; eye test, prescription and advance receipt prints; product form."""
from datetime import datetime, timedelta

from sqlalchemy import select

from test_visit_flow import _db, _login
from optiflow.models import (Category, Customer, CustomerAdvance, Doctor, EyeExam, Patient, Prescription, Product,
                             SalesOrder)


def test_patients_can_be_added_everywhere_without_a_date_of_birth():
    client = _login("printadmin", "admin")
    who = {"gender": "f", "place": "Kochi"}
    r = client.post("/customers/new", data={"name": "No Dob Page", "phone": "9855500001", **who}, follow_redirects=False)
    assert r.status_code == 303, r.text
    c = client.post("/api/customers/quick", data={"name": "No Dob Pop", "phone": "9855500002", **who})
    assert c.status_code == 200 and c.json()["patients"][0]["age"] is None, c.text
    kid = client.post(f"/api/customers/{c.json()['id']}/patients", data={"name": "Kid", "relation": "child", "gender": "m"})
    assert kid.status_code == 200, kid.text
    r = client.post("/visits", data={"shop_id": "1", "name": "No Dob Visit", "phone": "9855500003", **who},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    # one that is typed is still checked
    later = (datetime.now() + timedelta(days=5)).strftime("%d/%m/%Y")
    r = client.post("/customers/new", data={"name": "Future", "phone": "9855500004", "birth_date": later, **who})
    assert r.status_code == 400 and "future" in r.text
    for page in ("/customers/new", "/exams/new", "/visits", "/orders/new"):
        assert "Date of birth *" not in client.get(page).text, page


def test_the_eye_test_and_the_prescription_print_separately():
    client = _login("printadmin", "admin")
    with _db() as db:
        cust = Customer(name="Print Person", phone="9855500010", place="Kochi")
        optom = Doctor(name="Opt Print", speciality="optometrist")
        doc = Doctor(name="Dr Print", speciality="ophthalmologist")
        db.add_all([cust, optom, doc])
        db.flush()
        pat = Patient(customer_id=cust.id, name="Print Person", relation="self", gender="f", mrd_no="MRD-PRINT1")
        db.add(pat)
        db.commit()
        cid, pid, oid, did = cust.id, pat.id, optom.id, doc.id
    r = client.post("/exams/new", data={"customer_id": str(cid), "patient_id": str(pid), "optometrist_id": str(oid),
                                        "od_sphere": "-1.25", "os_sphere": "-1.50", "od_va": "6/9"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        eid = db.execute(select(EyeExam.id).where(EyeExam.customer_id == cid)).scalar_one()
    page = client.get(f"/exams/{eid}").text
    assert f"/exams/{eid}/result" in page and f"/exams/{eid}/print" not in page  # nothing prescribed yet
    r = client.post(f"/exams/{eid}/prescribe", data={"doctor_id": str(did), "od_sphere": "-1.75", "os_sphere": "-1.50",
                                                     "diagnosis": "Myopia"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert f"/exams/{eid}/print" in client.get(r.headers["location"]).text
    test, rx = client.get(f"/exams/{eid}/result").text, client.get(f"/exams/{eid}/print").text
    assert "EYE TEST RESULT" in test and "-1.25" in test and "-1.75" not in test and "6/9" in test
    assert "Opt Print" in test and "Myopia" not in test
    assert "-1.75" in rx and "Dr Print" in rx and "Myopia" in rx
    for url in (f"/customers/{cid}", "/exams?q=Print+Person", f"/exams/{eid}"):
        body = client.get(url).text
        assert f"/exams/{eid}/result" in body and f"/exams/{eid}/print" in body, url


def test_advance_receipts_show_what_was_paid_and_what_is_left():
    client = _login("printadmin", "admin")
    with _db() as db:
        cust = Customer(name="Advance Person", phone="9855500020", place="Kochi")
        db.add(cust)
        db.flush()
        order = SalesOrder(number="SO-ADVRCPT", customer_id=cust.id, shop_id=1, status="open", subtotal=1000, total=1000)
        db.add(order)
        db.commit()
        cid, oid = cust.id, order.id
    locations = []
    for amount in ("300", "200"):
        r = client.post(f"/orders/{oid}/collect", data={"amount": amount, "method": "card"}, follow_redirects=False)
        assert r.status_code == 303, r.text
        locations.append(r.headers["location"])
    with _db() as db:
        first, second = db.execute(select(CustomerAdvance.id).where(CustomerAdvance.order_id == oid)
                                   .order_by(CustomerAdvance.id)).scalars()
    page = client.get(locations[1]).text
    assert "Print advance receipt" in page and f"/advances/{first}/receipt" in page
    one, two = client.get(f"/advances/{first}/receipt").text, client.get(f"/advances/{second}/receipt").text
    assert "ADVANCE RECEIPT" in one and "SO-ADVRCPT" in one and "300.00" in one and "700.00" in one
    assert "Paid earlier" not in one                      # a reprint reads as it did on the day
    assert "Paid earlier" in two and "200.00" in two and "500.00" in two
    # money taken without an order
    r = client.post("/advances", data={"customer_id": str(cid), "amount": "75", "method": "card", "shop_id": "1"},
                    follow_redirects=False)
    assert "saved=" in r.headers["location"] and "Print receipt" in client.get(r.headers["location"]).text
    loose = client.get(f"/advances/{r.headers['location'].split('=')[1]}/receipt").text
    assert "75.00" in loose and "Balance to pay" not in loose
    assert client.get("/advances/999999/receipt").status_code == 404


def test_new_product_form_is_on_top_and_asks_for_a_product_name():
    client = _login("printadmin", "admin")
    page = client.get("/products").text
    assert page.index("Add a new product") < page.index("Products already added")
    assert 'name="product_name"' in page and "Product name *" in page and 'name="name"' not in page
    with _db() as db:
        cat = db.execute(select(Category.id).where(Category.kind != "", Category.active.is_(True))).scalars().first()
    r = client.post("/products", data={"product_name": "Top Form Frame", "category_id": str(cat), "price": "999",
                                       "tax_rate": "0.05"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        p = db.execute(select(Product).where(Product.name == "Top Form Frame")).scalar_one()
    assert "Top Form Frame</b> added" in client.get(r.headers["location"]).text
    r = client.post(f"/products/{p.id}/edit", data={"product_name": "Renamed Frame", "sku": p.sku, "price": "999",
                                                    "cost": "0", "tax_rate": "0.05", "kind": p.kind, "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    with _db() as db:
        assert db.get(Product, p.id).name == "Renamed Frame"
