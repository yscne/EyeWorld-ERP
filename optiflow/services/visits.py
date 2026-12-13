"""A patient's way through the shop: registered (MRD number), eye test,
doctor, choosing frames and lenses, order with advance, full payment."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Customer, Doctor, EyeExam, Patient, Prescription, SalesOrder, Visit
from . import clinical
from . import customers as cust_svc
from .sync_capture import capture, txn

STAGES = [("test", "Eye test"), ("doctor", "Doctor"), ("shop", "Choosing frame & lens"),
          ("ordered", "Ordered")]
LABEL = {**dict(STAGES), "done": "Finished", "left": "Left"}
OPEN = tuple(s for s, _ in STAGES)
# the eye test as stored on the exam, and the same value on the prescription
POWER = {"od_sphere": "right_sphere", "od_cylinder": "right_cylinder", "od_axis": "right_axis", "od_add": "right_add",
         "os_sphere": "left_sphere", "os_cylinder": "left_cylinder", "os_axis": "left_axis", "os_add": "left_add",
         "pd_distance": "pd"}
_NAMES = {"sphere": "SPH", "cylinder": "CYL", "axis": "axis", "add": "add", "distance": "PD", "near": "near PD",
          "iop": "eye pressure"}
_LIMITS = {"sphere": (-30, 30), "cylinder": (-12, 12), "axis": (0, 180), "add": (0, 5), "distance": (20, 90),
           "near": (20, 90), "iop": (0, 80)}


def read_power(form) -> dict:
    """The refraction typed on a form, checked."""
    out = {}
    for key in (*POWER, "pd_near", "od_iop", "os_iop"):
        raw, part = str(form.get(key) or "").strip(), key.split("_")[1]
        side = {"od": "right eye ", "os": "left eye "}.get(key[:2], "")
        if not raw:
            out[key] = None
            continue
        try:
            val = float(raw)
        except ValueError:
            raise ValueError(f"{side}{_NAMES[part]} must be a number")
        low, high = _LIMITS[part]
        if not low <= val <= high:
            raise ValueError(f"{side}{_NAMES[part]} must be between {low} and {high}")
        out[key] = int(val) if part == "axis" else val
    for eye, side in (("od", "right"), ("os", "left")):
        if out[f"{eye}_cylinder"] and out[f"{eye}_axis"] is None:
            raise ValueError(f"the {side} eye has a CYL, so it needs an axis")
    return out


def _save(session: Session, visit: Visit, t) -> None:
    if visit.stage not in OPEN and not visit.closed_at:
        visit.closed_at = datetime.utcnow()
    session.flush()
    capture(session, visit, "update", t)


def _doctor_id(session: Session, raw) -> int | None:
    raw = str(raw or "")
    return int(raw) if raw.isdigit() and session.get(Doctor, int(raw)) else None


def person(session: Session, form) -> tuple[Customer, Patient]:
    """The account and the patient typed or picked on a form.

    customer_id picks a known account; otherwise the phone number finds one or
    opens a new account in the holder's name (name). patient_id is "0" for the
    account holder, a patient id, or "new" for someone else on the number
    (patient_name, or name when the account was picked). Date of birth and
    gender belong to the patient."""
    from ..web import parse_date
    raw_c, raw_p = str(form.get("customer_id") or ""), str(form.get("patient_id") or "")
    name, gender = str(form.get("name") or ""), str(form.get("gender") or "")
    other = " ".join(str(form.get("patient_name") or "").split())
    try:
        born = parse_date(form.get("birth_date")) if str(form.get("birth_date") or "").strip() else None
    except ValueError:
        raise ValueError("enter the date of birth as dd/mm/yyyy")
    cust = None
    if raw_c.isdigit() and int(raw_c):
        cust = session.get(Customer, int(raw_c))
        if not cust:
            raise ValueError("that customer is no longer on file — search again")
        cust_svc.set_place(session, cust, form.get("place", ""))
    elif cust_svc.digits_of(form.get("phone")):
        cust = cust_svc.find_by_phone(session, form.get("phone"))
        if cust:
            cust_svc.set_place(session, cust, form.get("place", ""))
        else:
            new = raw_p == "new"
            cust = cust_svc.quick_create(session, phone=form.get("phone"), name=name,
                                         birth_date=None if new else born, gender="" if new else gender,
                                         place=form.get("place", ""), holder_is_patient=not new)
            if not new:
                return cust, _fill_gaps(session, cust_svc.holder_patient(session, cust), born, gender)
    else:
        raise ValueError("enter the customer's phone number")
    if raw_p == "new":
        patient = cust_svc.add_patient(session, cust, name=other or name, birth_date=born, gender=gender,
                                       relation=str(form.get("relation") or "other"))
    else:
        patient = _fill_gaps(session, cust_svc.resolve_patient(session, cust, raw_p or "0"), born, gender)
    return cust, patient


def _fill_gaps(session: Session, patient: Patient, born, gender: str) -> Patient:
    """A date of birth or gender typed for someone on file who had none."""
    changed = False
    if born and not patient.birth_date:
        if born > datetime.utcnow():
            raise ValueError("date of birth cannot be in the future")
        patient.birth_date, changed = born, True
    if gender in cust_svc.GENDERS and gender and not patient.gender:
        patient.gender, changed = gender, True
    if changed:
        with txn() as t:
            session.flush()
            capture(session, patient, "update", t)
    return patient


def check_details(cust: Customer, patient: Patient) -> None:
    """The eye test needs who the patient is: date of birth, gender and place."""
    missing = [what for what, ok in (("date of birth", patient.birth_date), ("gender", patient.gender),
                                     ("place", (cust.place or "").strip())) if not ok]
    if missing:
        raise ValueError("enter the patient's " + " and ".join(
            [", ".join(missing[:-1]), missing[-1]] if len(missing) > 1 else missing))


def _open_visit(session: Session, patient: Patient, shop_id: int) -> Visit | None:
    return session.execute(select(Visit).where(Visit.patient_id == patient.id, Visit.shop_id == shop_id,
                                               Visit.stage.in_(("test", "doctor", "shop")))).scalars().first()


def _queue(session: Session, cust: Customer, patient: Patient, *, shop_id: int, stage: str,
           reason: str, user_id: int | None) -> Visit:
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with txn() as t:
        token = session.execute(select(func.max(Visit.token)).where(
            Visit.shop_id == shop_id, Visit.created_at >= today)).scalar() or 0
        visit = Visit(token=token + 1, shop_id=shop_id, customer_id=cust.id, patient_id=patient.id,
                      stage=stage, reason=reason, created_by=user_id)
        session.add(visit)
        session.flush()
        capture(session, visit, "insert", t)
    return visit


def exam_visit(session: Session, exam: EyeExam, *, user_id: int | None) -> Visit | None:
    """An eye test saved from the optometrist's form sends the patient on to the
    doctor: it joins their waiting visit, or opens one at the doctor."""
    patient = session.get(Patient, exam.patient_id) if exam.patient_id else None
    cust = session.get(Customer, exam.customer_id)
    if not patient or not cust:
        return None
    visit = _open_visit(session, patient, exam.shop_id)
    if visit and visit.stage != "test":
        return None  # already past the test; the exam stays on its own
    with txn() as t:
        if not visit:
            visit = _queue(session, cust, patient, shop_id=exam.shop_id, stage="test",
                           reason="Eye test", user_id=user_id)
        link_exam(session, visit, exam, t)
    return visit


def register(session: Session, form, *, shop_id: int, user_id: int | None) -> Visit:
    """Find or add the customer and patient, and put them in the queue."""
    cust, patient = person(session, form)
    check_details(cust, patient)
    waiting = session.execute(select(Visit).where(Visit.patient_id == patient.id, Visit.shop_id == shop_id,
                                                  Visit.stage.in_(("test", "doctor", "shop")))).scalars().first()
    if waiting:
        raise ValueError(f"{patient.name} is already in the queue (token {waiting.token})")
    stage = str(form.get("stage") or "test")
    return _queue(session, cust, patient, shop_id=shop_id,
                  stage=stage if stage in ("test", "doctor", "shop") else "test",
                  reason=" ".join(str(form.get("reason") or "").split())[:200], user_id=user_id)


def _power_type(p: dict) -> str:
    both = lambda part: [p[f"{eye}_{part}"] or 0 for eye in ("od", "os")]  # noqa: E731
    sph = max(both("sphere"), key=abs)
    if any(both("add")):
        return "presbyopia"
    if sph:
        return "myopia" if sph < 0 else "hypermetropia"
    return "astigmatism" if any(both("cylinder")) else "emmetropia"


def add_test(session: Session, visit: Visit, form) -> Prescription:
    """Save the eye test; it becomes the patient's prescription, with its number."""
    if visit.stage not in ("test", "doctor", "shop"):
        raise ValueError("this visit is already past the eye test")
    power = read_power(form)
    if not any(v is not None for k, v in power.items() if k in POWER):
        raise ValueError("enter the test result first")
    fields = {**power, "od_va": str(form.get("od_va") or "")[:20], "os_va": str(form.get("os_va") or "")[:20],
              "notes": str(form.get("notes") or "").strip(), "power_type": _power_type(power)}
    with txn() as t:
        exam = clinical.create_exam(session, customer_id=visit.customer_id, patient_id=visit.patient_id,
                                    shop_id=visit.shop_id, optometrist_id=_doctor_id(session, form.get("optometrist_id")),
                                    fields=fields)
        rx = link_exam(session, visit, exam, t)
    return rx


def link_exam(session: Session, visit: Visit, exam: EyeExam, t) -> Prescription | None:
    rx = clinical.prescription_of(session, exam.id)
    visit.exam_id, visit.prescription_id = exam.id, rx.id if rx else None
    visit.stage = "doctor"
    _save(session, visit, t)
    return rx


def doctor_done(session: Session, visit: Visit, form) -> None:
    """The doctor's findings on the test; the power on the prescription can be
    corrected, the test keeps what was measured."""
    if visit.stage not in ("doctor", "shop"):
        raise ValueError("this visit is not with the doctor")
    with txn() as t:
        rx = session.get(Prescription, visit.prescription_id) if visit.prescription_id else None
        if rx and "od_sphere" in form:
            power = read_power(form)
            for exam_field, rx_field in POWER.items():
                setattr(rx, rx_field, power[exam_field])
            session.flush()
            capture(session, rx, "update", t)
        visit.doctor_id = _doctor_id(session, form.get("doctor_id"))
        visit.diagnosis = " ".join(str(form.get("diagnosis") or "").split())[:300]
        visit.advice = str(form.get("advice") or "").strip()[:1000]
        exam = session.get(EyeExam, visit.exam_id) if visit.exam_id else None
        if exam and visit.doctor_id:
            exam.doctor_id = visit.doctor_id
            capture(session, exam, "update", t)
        if rx:  # the same findings on the prescription itself
            rx.doctor_id, rx.diagnosis, rx.advice = visit.doctor_id, visit.diagnosis, visit.advice
            rx.prescribed_at = datetime.utcnow()
            session.flush()
            capture(session, rx, "update", t)
        visit.stage = "done" if form.get("next") == "done" else "shop"
        _save(session, visit, t)


REVIEW_MONTHS = (3, 6, 12, 24)


def prescribe(session: Session, exam: EyeExam, form) -> Prescription:
    """The doctor's prescription written on an eye test: final power (the
    test keeps what was measured), diagnosis, advice and when to come back.
    The patient's waiting visit moves on to the shop."""
    if any(v is not None for k, v in read_power(form).items() if k in POWER):
        power = read_power(form)
    else:
        raise ValueError("enter the power to prescribe")
    doctor_id = _doctor_id(session, form.get("doctor_id"))
    any_doctor = session.execute(select(Doctor.id).where(Doctor.active == True,  # noqa: E712
                                                         Doctor.speciality == "ophthalmologist")).first()
    if any_doctor and not doctor_id:
        raise ValueError("pick the doctor writing the prescription")
    diagnosis = " ".join(str(form.get("diagnosis") or "").split())[:300]
    advice = str(form.get("advice") or "").strip()[:1000]
    raw_review = str(form.get("review_months") or "")
    with txn() as t:
        rx = clinical.prescription_of(session, exam.id)
        if rx is None:
            rx = clinical._prescribe(session, exam, session.get(Customer, exam.customer_id))
        for exam_field, rx_field in POWER.items():
            setattr(rx, rx_field, power[exam_field])
        rx.doctor_id, rx.diagnosis, rx.advice = doctor_id, diagnosis, advice
        rx.prescribed_at = datetime.utcnow()
        session.flush()
        capture(session, rx, "update", t)
        exam.doctor_id = doctor_id
        if raw_review.isdigit() and int(raw_review) in REVIEW_MONTHS:
            exam.recall_date = clinical.months_after(datetime.utcnow(), int(raw_review))
        session.flush()
        capture(session, exam, "update", t)
        visit = session.execute(select(Visit).where(Visit.exam_id == exam.id)
                                .order_by(Visit.id.desc())).scalars().first()
        if visit and visit.stage in ("test", "doctor", "shop"):
            visit.prescription_id = rx.id
            visit.doctor_id, visit.diagnosis, visit.advice = doctor_id, diagnosis, advice
            visit.stage = "done" if form.get("next") == "done" else "shop"
            _save(session, visit, t)
    return rx


def move(session: Session, visit: Visit, stage: str) -> None:
    if visit.stage not in ("test", "doctor", "shop") or stage not in ("test", "doctor", "shop", "done", "left"):
        raise ValueError("this visit cannot go there")
    with txn() as t:
        visit.stage = stage
        _save(session, visit, t)


# ------------------------------------------------------------ order steps
def order_made(session: Session, order: SalesOrder, t) -> None:
    """The patient chose and ordered: their waiting visit follows the order."""
    if not order.customer_id:
        return
    stmt = select(Visit).where(Visit.customer_id == order.customer_id, Visit.shop_id == order.shop_id,
                               Visit.stage == "shop").order_by(Visit.id.desc())
    if order.prescription_id or order.patient_id:
        stmt = stmt.where(or_(Visit.patient_id == (order.patient_id or 0),
                              Visit.prescription_id == (order.prescription_id or 0)))
    found = session.execute(stmt).scalars().all()
    if len(found) == 1 or (found and (order.prescription_id or order.patient_id)):
        found[0].stage, found[0].order_id = "ordered", order.id
        _save(session, found[0], t)


def order_changed(session: Session, order: SalesOrder, t) -> None:
    """Delivered and paid ends the visit; a cancelled order sends it back to the shop."""
    visit = session.execute(select(Visit).where(Visit.order_id == order.id, Visit.stage == "ordered")).scalars().first()
    if not visit:
        return
    if order.status == "completed":
        visit.stage = "done"
    elif order.status == "cancelled":
        visit.stage, visit.order_id = "shop", None
    else:
        return
    _save(session, visit, t)


def sold(session: Session, customer_id: int | None, shop_id: int) -> None:
    """Bought at the till without an order: the one visit in the shop is over."""
    if not customer_id:
        return
    found = session.execute(select(Visit).where(Visit.customer_id == customer_id, Visit.shop_id == shop_id,
                                                Visit.stage == "shop")).scalars().all()
    if len(found) == 1:
        with txn() as t:
            found[0].stage = "done"
            _save(session, found[0], t)


def rows(session: Session, visits: list[Visit]) -> list[dict]:
    from .orders import order_money
    out = []
    for v in visits:
        order = session.get(SalesOrder, v.order_id) if v.order_id else None
        out.append({"v": v, "patient": session.get(Patient, v.patient_id),
                    "customer": session.get(Customer, v.customer_id),
                    "rx": session.get(Prescription, v.prescription_id) if v.prescription_id else None,
                    "order": order, "money": order_money(session, order) if order else None})
    return out
