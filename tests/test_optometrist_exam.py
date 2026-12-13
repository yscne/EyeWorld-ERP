"""The optometrist's Eye Test form: patient details and the test on one page,
the Test Records list, and a menu with only what the optometrist needs."""
from __future__ import annotations

from sqlalchemy import select

from test_visit_flow import _db, _login

from optiflow.models import Customer, Doctor, EyeExam, Patient, Prescription, Visit
from optiflow.templates_ctx import SIDEBAR

POWER = {"od_sphere": "-1.25", "os_sphere": "-1.00", "pd_distance": "63"}


def _optom() -> str:
    with _db() as db:
        d = db.execute(select(Doctor).where(Doctor.speciality == "optometrist", Doctor.active == True)  # noqa: E712
                       ).scalars().first()
        if not d:
            d = Doctor(name="Test Optometrist", speciality="optometrist", active=True)
            db.add(d)
            db.commit()
        return str(d.id)


def _new(phone: str, name: str, **extra) -> dict:
    return {"shop_id": "1", "phone": phone, "name": name, "patient_id": "0", "place": "Aluva",
            "birth_date": "04/05/1990", "gender": "f", "optometrist_id": _optom(), **POWER, **extra}


def test_a_new_patient_and_their_test_on_one_form_go_to_the_doctor():
    client = _login("examopt1", "optometrist")
    r = client.post("/exams/new", data=_new("98470 11122", "Anu Thomas"), follow_redirects=False)
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith("/visits/")
    with _db() as db:
        cust = db.execute(select(Customer).where(Customer.phone == "9847011122")).scalar_one()
        assert (cust.name, cust.place) == ("Anu Thomas", "Aluva")
        holder = db.execute(select(Patient).where(Patient.customer_id == cust.id)).scalar_one()
        assert (holder.relation, holder.gender, holder.birth_date.year) == ("self", "f", 1990) and holder.mrd_no
        exam = db.execute(select(EyeExam).where(EyeExam.customer_id == cust.id)).scalar_one()
        assert exam.patient_id == holder.id and exam.od_sphere == -1.25 and exam.doctor_id is None
        assert exam.power_type == "myopia"  # worked out from the power
        visit = db.execute(select(Visit).where(Visit.patient_id == holder.id)).scalar_one()
        assert visit.stage == "doctor" and visit.exam_id == exam.id
        assert db.get(Prescription, visit.prescription_id).right_sphere == -1.25


def test_a_known_number_with_or_without_91_finds_the_account_and_adds_a_family_member():
    client = _login("examopt2", "optometrist")
    client.post("/exams/new", data=_new("9847022233", "Ravi K"))
    r = client.post("/exams/new", data=_new("+91 98470-22233", "ignored", patient_id="new",
                                             patient_name="Meera Ravi", relation="child",
                                             birth_date="01/02/2015"), follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        custs = db.execute(select(Customer).where(Customer.phone == "9847022233")).scalars().all()
        assert len(custs) == 1 and custs[0].name == "Ravi K"
        kid = db.execute(select(Patient).where(Patient.name == "Meera Ravi")).scalar_one()
        assert kid.customer_id == custs[0].id and kid.relation == "child" and kid.birth_date.year == 2015
        assert db.execute(select(EyeExam).where(EyeExam.patient_id == kid.id)).scalar_one()


def test_search_by_phone_or_mrd_shows_name_phone_and_mrd():
    client = _login("examopt3", "optometrist")
    client.post("/exams/new", data=_new("9847033344", "Joby Mathew"))
    by_phone = client.get("/api/patients/search", params={"by": "phone", "q": "+91 9847033344"}).json()
    assert [(p["name"], p["phone"]) for p in by_phone] == [("Joby Mathew", "9847033344")]
    mrd = by_phone[0]["mrd"]
    assert mrd.startswith("MRD-")
    by_mrd = client.get("/api/patients/search", params={"by": "mrd", "q": mrd}).json()
    assert [p["mrd"] for p in by_mrd] == [mrd]
    assert client.get("/api/patients/search", params={"by": "mrd", "q": "Joby"}).json() == []
    last = client.get(f"/api/patients/{by_phone[0]['id']}/last-test").json()
    assert last["power"]["od_sphere"] == -1.25 and last["rx"].startswith("PRX")


def test_dob_gender_and_place_are_required_and_filled_in_for_people_on_file():
    client = _login("examopt4", "optometrist")
    for missing, words in (("birth_date", "date of birth"), ("gender", "gender"), ("place", "place")):
        data = _new("9847044455", "Lissy")
        data.pop(missing)
        r = client.post("/exams/new", data=data)
        assert r.status_code == 409 and words in r.text, r.text
    with _db() as db:  # nothing half-saved
        assert db.execute(select(Customer).where(Customer.phone == "9847044455")).first() is None
        # someone on file with no date of birth or gender yet
        cust = Customer(name="Old Record", phone="9847055566", place="Kochi")
        db.add(cust)
        db.flush()
        db.add(Patient(customer_id=cust.id, name="Old Record", relation="self", mrd_no="MRD-990001"))
        db.commit()
        cid = cust.id
    r = client.post("/exams/new", data={**_new("9847055566", "Old Record"), "customer_id": str(cid)},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        p = db.execute(select(Patient).where(Patient.customer_id == cid)).scalar_one()
        assert p.gender == "f" and p.birth_date.year == 1990


def test_the_test_needs_a_result_an_axis_with_cylinder_and_the_optometrist():
    client = _login("examopt5", "optometrist")
    base = _new("9847066677", "Sona")
    for bad, why in (({"od_sphere": "", "os_sphere": "", "pd_distance": ""}, "test result"),
                     ({"od_cylinder": "-0.75"}, "axis"),
                     ({"optometrist_id": ""}, "optometrist"),
                     ({"od_sphere": "-45"}, "between")):
        r = client.post("/exams/new", data={**base, **bad})
        assert r.status_code == 409 and why in r.text, (bad, r.text)


def test_save_and_next_and_the_old_quick_page():
    client = _login("examopt6", "optometrist")
    r = client.post("/exams/new", data=_new("9847077788", "Joby", again="1"), follow_redirects=False)
    assert r.headers["location"].endswith("/exams/new")
    assert client.get("/clinic/quick", follow_redirects=False).headers["location"].endswith("/exams/new")
    page = client.get("/exams/new").text
    assert 'name="doctor_id"' not in page and 'id="xMrd"' in page


def test_test_records_lists_and_finds_every_test():
    client = _login("examopt7", "optometrist")
    client.post("/exams/new", data=_new("9847088899", "Record Person"))
    page = client.get("/exams").text
    assert "Test Records" in page and "Record Person" in page
    with _db() as db:
        p = db.execute(select(Patient).where(Patient.name == "Record Person")).scalar_one()
        rx = db.execute(select(Prescription).where(Prescription.patient_id == p.id)).scalar_one()
    for q in ("9847088899", p.mrd_no, rx.number, "record pers"):
        assert "Record Person" in client.get("/exams", params={"q": q}).text, q
    assert "Record Person" not in client.get("/exams", params={"q": "nobody-like-this"}).text
    assert "not a date" in client.get("/exams", params={"date_from": "31/31/2026"}).text


def test_optometrist_menu_pins_only_what_they_use():
    menu = SIDEBAR["optometrist"]
    pinned = [i["path"] for s in menu if s["pinned"] for i in s["items"]]
    assert pinned == ["/dashboard", "/exams/new", "/exams", "/customers", "/customers/new"]
    every = [i["path"] for s in menu for i in s["items"]]
    assert "/pos" not in every and "/sales" not in every
    assert "/visits" in every and "/prescriptions" in every  # still reachable, just not pinned
    assert "/pos" in [i["path"] for s in SIDEBAR["manager"] if s["pinned"] for i in s["items"]]


def test_every_new_patient_needs_dob_gender_and_place():
    client = _login("examopt8", "manager")
    base = {"shop_id": "1", "phone": "9847099911", "name": "Visit New"}
    r = client.post("/visits", data=base)
    assert r.status_code == 409 and "date of birth, gender and place" in r.text
    r = client.post("/customers/new", data={"name": "Page New", "phone": "9847099912"})
    assert r.status_code == 400 and "date of birth" in r.text
    r = client.post("/api/customers/quick", data={"name": "Popup New", "phone": "9847099913", "place": "Kochi"})
    assert r.status_code == 409 and "date of birth and gender" in r.text
    ok = client.post("/visits", data={**base, "birth_date": "02/03/1988", "gender": "m", "place": "Aluva"},
                     follow_redirects=False)
    assert ok.status_code == 303, ok.text
    with _db() as db:
        cid = db.execute(select(Customer.id).where(Customer.phone == "9847099911")).scalar_one()
    r = client.post(f"/api/customers/{cid}/patients", data={"name": "Kid", "relation": "child"})
    assert r.status_code == 409 and "date of birth and gender" in r.text
    # a typed customer on a sales order is refused without them, pointing to + New customer
    r = client.post("/orders/new", data={"customer_name": "Typed", "customer_phone": "9847099914",
                                         "lines": '[{"product_id": 1, "qty": 1, "unit_price": 100}]'})
    assert r.status_code == 409 and "New customer" in r.text
