"""The doctor: picks a patient's eye test from Test Records and writes the
prescription on it, so the test, prescription, visit and patient stay linked."""
from __future__ import annotations

from sqlalchemy import select

from test_optometrist_exam import _new
from test_visit_flow import _db, _login

from optiflow.models import Doctor, EyeExam, Patient, Prescription, Visit
from optiflow.templates_ctx import SIDEBAR


def _doctor_id() -> str:
    with _db() as db:
        d = db.execute(select(Doctor).where(Doctor.speciality == "ophthalmologist", Doctor.active == True)  # noqa: E712
                       ).scalars().first()
        if not d:
            d = Doctor(name="Test Ophthalmologist", speciality="ophthalmologist", active=True)
            db.add(d)
            db.commit()
        return str(d.id)


def _tested(phone: str, name: str) -> EyeExam:
    optom = _login("drflow_optom", "optometrist")
    r = optom.post("/exams/new", data=_new(phone, name, od_cylinder="-0.50", od_axis="90"), follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        p = db.execute(select(Patient).where(Patient.name == name)).scalar_one()
        return db.execute(select(EyeExam).where(EyeExam.patient_id == p.id)).scalar_one()


def test_the_doctor_sees_who_is_waiting_and_prescribes_on_the_test():
    exam = _tested("9847100001", "Waiting Patient")
    doc = _login("drflow_doc", "doctor")
    assert doc.get("/", follow_redirects=False).headers["location"] == "/exams"
    waiting = doc.get("/exams").text  # a doctor opens on the waiting list
    assert "Waiting Patient" in waiting and f'/exams/{exam.id}/prescribe' in waiting
    page = doc.get(f"/exams/{exam.id}/prescribe").text
    assert "Waiting Patient" in page and 'name="od_sphere"' in page and 'value="-1.25"' in page

    r = doc.post(f"/exams/{exam.id}/prescribe", data={
        "doctor_id": _doctor_id(), "od_sphere": "-1.50", "od_cylinder": "-0.50", "od_axis": "90",
        "os_sphere": "-1.00", "pd_distance": "63", "diagnosis": "Myopia with astigmatism",
        "advice": "Single vision lenses; Anti-glare coating", "review_months": "6"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert "saved=" in r.headers["location"]
    with _db() as db:
        rx = db.execute(select(Prescription).where(Prescription.exam_id == exam.id)).scalar_one()
        assert (rx.right_sphere, rx.left_sphere, rx.diagnosis) == (-1.5, -1.0, "Myopia with astigmatism")
        assert rx.doctor_id == int(_doctor_id()) and rx.prescribed_at and rx.patient_id == exam.patient_id
        e = db.get(EyeExam, exam.id)
        assert e.od_sphere == -1.25  # the test keeps what was measured
        assert e.doctor_id == rx.doctor_id
        assert (e.recall_date - e.exam_date).days in range(170, 190)
        v = db.execute(select(Visit).where(Visit.exam_id == exam.id)).scalar_one()
        assert v.stage == "shop" and v.prescription_id == rx.id and v.diagnosis == rx.diagnosis
    assert "Waiting Patient" not in doc.get("/exams?status=waiting").text
    done = doc.get("/exams?status=done").text
    assert "Waiting Patient" in done and "Myopia with astigmatism" in done
    printed = doc.get(f"/exams/{exam.id}/print").text
    assert "Myopia with astigmatism" in printed and "Recall for next exam" in printed


def test_the_prescription_needs_a_power_and_the_doctor():
    exam = _tested("9847100002", "Check Patient")
    doc = _login("drflow_doc", "doctor")
    r = doc.post(f"/exams/{exam.id}/prescribe", data={"doctor_id": _doctor_id()})
    assert r.status_code == 409 and "power" in r.text
    r = doc.post(f"/exams/{exam.id}/prescribe", data={"od_sphere": "-1"})
    assert r.status_code == 409 and "doctor" in r.text
    r = doc.post(f"/exams/{exam.id}/prescribe", data={"doctor_id": _doctor_id(), "od_sphere": "-1", "od_cylinder": "-1"})
    assert r.status_code == 409 and "axis" in r.text


def test_the_doctor_has_only_test_records_and_patients():
    menu = SIDEBAR["doctor"]
    assert [i["path"] for s in menu for i in s["items"]] == ["/exams", "/customers"]
    doc = _login("drflow_doc", "doctor")
    for path in ("/pos", "/orders/new", "/sales", "/inventory", "/accounting"):
        assert doc.get(path).status_code == 403, path
    assert doc.get("/customers").status_code == 200
    with _db() as db:
        cid = db.execute(select(Patient.customer_id).where(Patient.name == "Waiting Patient")).scalars().first()
    if cid:
        page = doc.get(f"/customers/{cid}").text
        assert "+ New Order" not in page and "/prescribe" in page


def test_the_visit_doctor_step_also_fills_the_prescription():
    exam = _tested("9847100003", "Visit Patient")
    manager = _login("drflow_mgr", "manager")
    with _db() as db:
        v = db.execute(select(Visit).where(Visit.exam_id == exam.id)).scalar_one()
    r = manager.post(f"/visits/{v.id}/doctor", data={"doctor_id": _doctor_id(), "diagnosis": "Presbyopia (reading)",
                                                     "advice": "Progressive lenses"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        rx = db.execute(select(Prescription).where(Prescription.exam_id == exam.id)).scalar_one()
        assert rx.diagnosis == "Presbyopia (reading)" and rx.prescribed_at and rx.doctor_id


def test_all_patients_finds_family_members_and_numbers_with_spaces():
    _tested("9847100004", "Family Holder")
    doc = _login("drflow_doc", "doctor")
    for q in ("98471 00004", "+91 9847100004", "Family Hold"):
        assert "Family Holder" in doc.get("/customers", params={"q": q}).text, q
    page = doc.get("/customers").text
    assert "All Patients" in page and "+ New Patient" not in page


def test_the_doctor_portal_has_no_test_form_or_new_patient_page():
    doc = _login("drflow_doc", "doctor")
    assert doc.get("/exams/new", follow_redirects=False).headers["location"] == "/exams"
    assert doc.get("/clinic/quick", follow_redirects=False).headers["location"] == "/exams"
    assert doc.get("/customers/new", follow_redirects=False).headers["location"] == "/exams"
    assert doc.post("/exams/new", data=_new("9847100009", "Not Allowed")).status_code == 403
    assert doc.post("/customers/new", data={"name": "X", "phone": "9847100008"}).status_code == 403
    # nor on a visit: the optometrist records the test
    with _db() as db:
        vid = db.execute(select(Visit.id).order_by(Visit.id.desc())).scalars().first()
    assert doc.post(f"/visits/{vid}/test", data={"r_sph": "-1"}).status_code == 403
    empty = doc.get("/exams", params={"q": "nobody-matches-this"}).text
    assert 'href="/exams/new' not in empty
    assert 'href="/exams/new' not in doc.get("/exams", params={"status": ""}).text
