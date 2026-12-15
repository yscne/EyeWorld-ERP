"""Clinical CRM & shop operations: eye exams, recalls, Rx print,
service tickets, lab jobs, warranty, insurance, appointments."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Appointment, ContactLensRx, Customer, Doctor,
                      EyeExam, InsuranceClaim, InsuranceProvider, LabJob,
                      MedicalPrescription, MedicalPrescriptionLine, Medicine,
                      Patient, Prescription, Product, Sale, SaleLine, ServiceTicket, Shop, Visit, Warranty)
from ..services import clinical
from ..services import customers as cust_svc
from ..services.common import next_number
from ..services.sync_capture import capture, txn
from ..web import bind, posted_shop_id, redirect, render, require_shop, shop_context

router = APIRouter()


def _perm(user, perm: str):
    if not (auth.has_perm(user, perm) or user.role == "admin"):
        raise HTTPException(403, "forbidden")


# ------------------------------------------------- technician fast entry
@router.get("/clinic/quick")
def quick_page(user=Depends(auth.require_user)):
    """The quick reading form is now part of the one eye test form."""
    _perm(user, "clinic")
    if user.role == "doctor":
        return redirect("/exams")
    return redirect("/exams/new")


# ------------------------------------------------------------- eye exams
@router.get("/exams")
def exams_list(request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session), q: str = "", date_from: str = "",
               date_to: str = "", optometrist_id: str = "", shop: str = "", status: str = "",
               saved: int = 0):
    """Test Records: every eye test given out, newest first, with its
    prescription number, to look up or reprint."""
    from sqlalchemy import or_
    from ..web import may_use_shop, parse_date
    _perm(user, "crm")
    shops = [s for s in db.execute(select(Shop).order_by(Shop.id)).scalars()
             if may_use_shop(user, s.id) and not s.is_head_office]
    stmt = (select(EyeExam, Customer, Patient, Prescription)
            .join(Customer, Customer.id == EyeExam.customer_id)
            .outerjoin(Patient, Patient.id == EyeExam.patient_id)
            .outerjoin(Prescription, Prescription.exam_id == EyeExam.id)
            .where(EyeExam.shop_id.in_([s.id for s in shops] or [0])))
    term = q.strip()
    if term:
        digits = cust_svc.digits_of(term)
        conds = [Customer.name.icontains(term, autoescape=True), Patient.name.icontains(term, autoescape=True),
                 Patient.mrd_no.icontains(term, autoescape=True), Prescription.number.icontains(term, autoescape=True)]
        if len(digits) >= 3:
            conds.append(cust_svc._phone_digits().contains(digits[-10:]))
        stmt = stmt.where(or_(*conds))
    errors = []
    for raw, op in ((date_from, "ge"), (date_to, "le")):
        if not raw.strip():
            continue
        try:
            day = parse_date(raw)
        except ValueError:
            errors.append(f"“{raw}” is not a date: use dd/mm/yyyy")
            continue
        stmt = stmt.where(EyeExam.exam_date >= day if op == "ge"
                          else EyeExam.exam_date < day + timedelta(days=1))
    if optometrist_id.isdigit():
        stmt = stmt.where(EyeExam.optometrist_id == int(optometrist_id))
    if shop.isdigit():
        stmt = stmt.where(EyeExam.shop_id == int(shop))
    # a doctor opens on the patients still waiting for their prescription
    if not status and user.role == "doctor" and not request.query_params:
        status = "waiting"
    # waiting: tested in the last week, no prescription written yet
    waiting_cond = (Prescription.prescribed_at.is_(None)) & (EyeExam.exam_date >= datetime.utcnow() - timedelta(days=7))
    waiting_n = db.execute(select(func.count()).select_from(stmt.where(waiting_cond).subquery())).scalar() or 0
    if status == "waiting":
        stmt = stmt.where(waiting_cond)
    elif status == "done":
        stmt = stmt.where(Prescription.prescribed_at.is_not(None))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = db.execute(stmt.order_by(EyeExam.exam_date.desc(), EyeExam.id.desc()).limit(300)).all()
    doctors = {d.id: d for d in db.execute(select(Doctor)).scalars()}
    saved_rx = db.get(Prescription, saved) if saved else None
    return render(request, "exams.html", {
        "user": user, "rows": rows, "total": total, "doctors": doctors, "errors": errors,
        "waiting_n": waiting_n, "can_prescribe": auth.has_perm(user, "clinic"),
        "saved_rx": saved_rx,
        "saved_who": db.get(Patient, saved_rx.patient_id) if saved_rx and saved_rx.patient_id else None,
        "optoms": [d for d in doctors.values() if d.speciality != "ophthalmologist"],
        "shops": shops, "all_shops": {s.id: s for s in shops},
        "f": {"q": q, "date_from": date_from, "date_to": date_to,
              "optometrist_id": optometrist_id, "shop": shop, "status": status},
        "can_test": auth.has_perm(user, "crm") and user.role != "doctor",
        "page_title": "Test Records",
    })


@router.get("/exams/new")
def exam_new(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session), customer_id: int = 0, visit_id: int = 0):
    _perm(user, "crm")
    if user.role == "doctor":  # the optometrist records tests; the doctor prescribes on them
        return redirect("/exams")
    visit = db.get(Visit, visit_id) if visit_id else None
    if visit:
        customer_id = visit.customer_id
    cust = db.get(Customer, customer_id) if customer_id and not visit else None
    pre = ({**cust_svc.holder_entry(db, cust), "customer_id": cust.id, "holder": cust.name,
            "phone": cust.phone, "place": cust.place} if cust else None)
    docs = db.execute(select(Doctor).where(Doctor.active == True)  # noqa: E712
                      .order_by(Doctor.name)).scalars().all()
    # the test is the optometrist's; the doctor comes after it, on the visit
    optoms = [d for d in docs if d.speciality != "ophthalmologist"]
    places = cust_svc.known_places(db)
    return render(request, "exam_new.html", {
        "user": user, "optoms": optoms, "places": places,
        **shop_context(request, db, user, "examForm"),
        "pre": pre, "genders": {k: v for k, v in cust_svc.GENDERS.items() if k},
        "relations": cust_svc.RELATIONS, "visit": visit,
        "visit_patient": db.get(Patient, visit.patient_id) if visit else None,
        "today": datetime.utcnow().strftime("%Y-%m-%d"),
        "page_title": "New Eye Exam",
    })


@router.post("/clinic/quick")
@router.post("/exams/new")
async def exam_create(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    if user.role == "doctor":
        raise HTTPException(403, "The optometrist records the eye test; the doctor prescribes on it.")
    form = await request.form()
    raw_visit = str(form.get("visit_id") or "")
    visit = db.get(Visit, int(raw_visit)) if raw_visit.isdigit() else None
    if visit:
        require_shop(user, visit.shop_id)
        if visit.stage not in ("test", "doctor", "shop"):
            raise HTTPException(409, "This visit is already past the eye test.")
    from ..services import visits as visit_svc
    shop_id = visit.shop_id if visit else posted_shop_id(request, db, user, form.get("shop_id"))

    def _person(key: str) -> int | None:
        raw = str(form.get(key) or "")
        return int(raw) if raw.isdigit() and db.get(Doctor, int(raw)) else None

    doctor_id = _person("doctor_id")
    optometrist_id = _person("optometrist_id")
    from ..web import parse_date
    try:
        exam_date = parse_date(form.get("exam_date")) if form.get("exam_date") else None
        if exam_date and exam_date > datetime.utcnow():
            raise ValueError("the exam date cannot be in the future")
        power = visit_svc.read_power(form)
        if not any(v is not None for k, v in power.items() if k in visit_svc.POWER):
            raise ValueError("enter the test result first")
        has_optoms = db.execute(select(Doctor.id).where(
            Doctor.active == True, Doctor.speciality != "ophthalmologist")).first()  # noqa: E712
        if has_optoms and not optometrist_id:
            raise ValueError("pick the optometrist who did the test")
        patient_id = visit.patient_id if visit else None
        if visit:
            cust_id = visit.customer_id
        else:
            cust, patient = visit_svc.person(db, form)
            visit_svc.check_details(cust, patient)
            cust_id, patient_id = cust.id, patient.id
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    fields = await bind(request, EyeExam, [
        "od_sphere", "od_cylinder", "od_axis", "od_add", "od_prism", "od_va",
        "os_sphere", "os_cylinder", "os_axis", "os_add", "os_prism", "os_va",
        "pd_distance", "pd_near", "od_seg_height", "os_seg_height",
        "od_iop", "os_iop", "vision_type", "power_type", "colour_vision",
        "binocular_notes", "anterior_seg", "fundus",
        "hist_diabetes", "hist_hypertension", "hist_heart", "hist_thyroid",
        "hist_pregnant", "family_eye_disease", "allergies", "medications",
        "occupation", "screen_hours", "outdoor_hours", "drives_night", "sports",
        "notes",
    ])
    fields.update(power)
    if fields.get("power_type") in (None, "", "auto"):
        fields["power_type"] = visit_svc._power_type(power)
    exam = clinical.create_exam(db, customer_id=cust_id, shop_id=shop_id,
                                patient_id=patient_id,
                                doctor_id=doctor_id,
                                optometrist_id=optometrist_id,
                                exam_date=exam_date, fields=fields)
    if visit:
        with txn() as t:
            visit_svc.link_exam(db, visit, exam, t)
    else:
        visit = visit_svc.exam_visit(db, exam, user_id=user.id)
    db.commit()
    if form.get("again"):
        return redirect("/exams/new")
    return redirect(f"/visits/{visit.id}" if visit else f"/exams/{exam.id}")


def _prescribe_ctx(db: Session, exam: EyeExam) -> dict:
    from ..services import visits as visit_svc
    cust = db.get(Customer, exam.customer_id)
    patient = db.get(Patient, exam.patient_id) if exam.patient_id else None
    rx = clinical.prescription_of(db, exam.id)
    docs = db.execute(select(Doctor).where(Doctor.active == True).order_by(Doctor.name)).scalars().all()  # noqa: E712
    earlier = db.execute(select(Prescription, EyeExam).outerjoin(EyeExam, EyeExam.id == Prescription.exam_id)
                         .where(Prescription.patient_id == (exam.patient_id or -1), Prescription.exam_id != exam.id)
                         .order_by(Prescription.id.desc()).limit(8)).all()
    return {"exam": exam, "cust": cust, "patient": patient, "rx": rx,
            "age": cust_svc.age_years(patient.birth_date if patient else cust.birth_date),
            "genders": cust_svc.GENDERS,
            "doctors": [d for d in docs if d.speciality == "ophthalmologist"] or docs,
            "optom": db.get(Doctor, exam.optometrist_id) if exam.optometrist_id else None,
            "all_docs": {d.id: d for d in docs},
            "earlier": earlier, "review_months": visit_svc.REVIEW_MONTHS,
            "visit": db.execute(select(Visit).where(Visit.exam_id == exam.id)
                                .order_by(Visit.id.desc())).scalars().first()}


@router.get("/exams/{exam_id}/prescribe")
def exam_prescribe_page(exam_id: int, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    """The doctor writes the prescription on a test result: everything stays linked."""
    _perm(user, "clinic")
    exam = db.get(EyeExam, exam_id)
    if not exam:
        raise HTTPException(404)
    require_shop(user, exam.shop_id)
    ctx = _prescribe_ctx(db, exam)
    return render(request, "rx_write.html", {
        "user": user, **ctx, "page_title": "Prescription — " + (ctx["patient"].name if ctx["patient"] else ctx["cust"].name)})


@router.post("/exams/{exam_id}/prescribe")
async def exam_prescribe(exam_id: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    from ..services import visits as visit_svc
    _perm(user, "clinic")
    exam = db.get(EyeExam, exam_id)
    if not exam:
        raise HTTPException(404)
    require_shop(user, exam.shop_id)
    form = await request.form()
    try:
        rx = visit_svc.prescribe(db, exam, form)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/exams?status=waiting&saved={rx.id}")


@router.get("/exams/{exam_id}")
def exam_view(exam_id: int, request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session)):
    exam = db.get(EyeExam, exam_id)
    if not exam:
        raise HTTPException(404)
    cust = db.get(Customer, exam.customer_id)
    doctor = db.get(Doctor, exam.doctor_id) if exam.doctor_id else None
    optom = db.get(Doctor, exam.optometrist_id) if exam.optometrist_id else None
    clrx = db.execute(select(ContactLensRx).where(ContactLensRx.exam_id == exam.id)
                      ).scalars().all()
    return render(request, "exam_view.html", {
        "user": user, "exam": exam, "cust": cust, "doctor": doctor,
        "optom": optom, "clrx": clrx, "rx": clinical.prescription_of(db, exam.id),
        "has_clinic": auth.has_perm(user, "clinic"),
        "patient": db.get(Patient, exam.patient_id) if exam.patient_id else None,
        "page_title": f"Exam — {cust.name if cust else exam.id}",
    })


@router.get("/exams/{exam_id}/result")
def exam_result_print(exam_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """The eye test result as measured; /print is the doctor's prescription."""
    exam = db.get(EyeExam, exam_id)
    if not exam:
        raise HTTPException(404)
    cust = db.get(Customer, exam.customer_id)
    patient = db.get(Patient, exam.patient_id) if exam.patient_id else None
    born = patient.birth_date if patient else (cust.birth_date if cust else None)
    return render(request, "exam_print.html", {
        "user": user, "exam": exam, "cust": cust, "patient": patient,
        "age": cust_svc.age_years(born, exam.exam_date), "genders": cust_svc.GENDERS,
        "optom": db.get(Doctor, exam.optometrist_id) if exam.optometrist_id else None,
        "shop": db.get(Shop, exam.shop_id), "page_title": "Eye test result"})


@router.get("/exams/{exam_id}/print")
def exam_print(exam_id: int, request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    exam = db.get(EyeExam, exam_id)
    if not exam:
        raise HTTPException(404)
    cust = db.get(Customer, exam.customer_id)
    rx = clinical.prescription_of(db, exam.id)
    doc_id = (rx.doctor_id if rx and rx.doctor_id else None) or exam.doctor_id
    doctor = db.get(Doctor, doc_id) if doc_id else None
    optom = db.get(Doctor, exam.optometrist_id) if exam.optometrist_id else None
    # medicines the doctor wrote on the same test go on the same sheet
    medicines = db.execute(select(MedicalPrescriptionLine).join(
        MedicalPrescription, MedicalPrescription.id == MedicalPrescriptionLine.prescription_id)
        .where(MedicalPrescription.exam_id == exam.id)
        .order_by(MedicalPrescription.id, MedicalPrescriptionLine.seq)).scalars().all()
    return render(request, "rx_print.html", {
        "medicines": medicines, "genders": cust_svc.GENDERS,
        "user": user, "exam": exam, "cust": cust, "doctor": doctor,
        "optom": optom,
        "rx": clinical.prescription_of(db, exam.id),
        "patient": db.get(Patient, exam.patient_id) if exam.patient_id else None,
        "visit": db.execute(select(Visit).where(Visit.exam_id == exam.id)).scalars().first(),
        "exam_print": True,  # template uses global identity
        "page_title": "Prescription",
        "print_mode": True,
    })


# ------------------------------------------------------------- recalls
@router.get("/crm/recalls")
def recalls(request: Request, user=Depends(auth.require_user),
            db: Session = Depends(get_main_session)):
    rows = clinical.due_recalls(db, within_days=60)
    return render(request, "recalls.html", {
        "user": user, "rows": rows, "page_title": "Recall Due List",
    })


# --------------------------------------------------------- contact lens rx
@router.post("/customers/{cid}/clrx")
async def clrx_add(cid: int, request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    data = await bind(request, ContactLensRx, [
        "od_brand", "od_bc", "od_dia", "od_power", "od_axis",
        "os_brand", "os_bc", "os_dia", "os_power", "os_axis",
        "od_add", "os_add", "wear_schedule", "fitter", "trial_given",
    ])
    form = await request.form()
    months = int(form.get("valid_months", 12) or 12)
    now = datetime.utcnow()
    rx = ContactLensRx(customer_id=cid, issued_on=now,
                       shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
                       expires_on=now + timedelta(days=months * 30), **data)
    with txn() as t:
        db.add(rx)
        db.flush()
        capture(db, rx, "insert", t)
    db.commit()
    return redirect(f"/customers/{cid}")


# --------------------------------------------------------- service tickets
@router.get("/service/tickets")
def tickets(request: Request, user=Depends(auth.require_user),
            db: Session = Depends(get_main_session), customer_id: int = 0):
    rows = db.execute(select(ServiceTicket).order_by(ServiceTicket.id.desc())
                      .limit(200)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    customers = sorted(
        (c for c in custs.values() if c.active),
        key=lambda c: c.name.lower(),
    )
    return render(request, "tickets.html", {
        "user": user, "rows": rows, "custs": custs, "customers": customers,
        "f_customer": customer_id, "page_title": "Service Tickets (Repairs)",
        **shop_context(request, db, user, "ticketForm"),
    })


@router.post("/service/tickets")
async def ticket_create(request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    data = await bind(request, ServiceTicket, [
        "customer_id", "sale_id", "ticket_type", "description",
        "is_warranty", "charge", "technician",
    ])
    if not data.get("customer_id"):
        raise HTTPException(400, "customer required")
    shop_id = posted_shop_id(request, db, user, (await request.form()).get("shop_id"))
    tk = ServiceTicket(number=next_number(db, ServiceTicket, "TCK"),
                       shop_id=shop_id, status="open", **data)
    with txn() as t:
        db.add(tk)
        db.flush()
        capture(db, tk, "insert", t)
    db.commit()
    return redirect("/service/tickets")


@router.post("/service/tickets/{tid}/status")
async def ticket_status(tid: int, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    form = await request.form()
    tk = db.get(ServiceTicket, tid)
    if not tk:
        raise HTTPException(404)
    tk.status = form.get("status", tk.status)
    if tk.status == "closed":
        tk.closed_at = datetime.utcnow()
    db.commit()
    return redirect("/service/tickets")


# -------------------------------------------------------------- lab jobs
@router.get("/lab/jobs")
def lab_jobs(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session), customer_id: int = 0):
    rows = db.execute(select(LabJob).order_by(LabJob.id.desc()).limit(200)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    from ..models import SalesOrder
    oids = {j.order_id for j in rows if j.order_id}
    orders = {o.id: o for o in db.execute(select(SalesOrder).where(SalesOrder.id.in_(oids))).scalars()} if oids else {}
    pids = {o.patient_id for o in orders.values() if o.patient_id}
    patients = {p.id: p for p in db.execute(select(Patient).where(Patient.id.in_(pids))).scalars()} if pids else {}
    from ..services import quality
    checks = {j.id: {"target": quality.target(db, j), "last": quality._latest(db, stage="outward", lab_job_id=j.id)}
              for j in rows if j.status == "fitted" and not j.lab_shop_id}
    return render(request, "lab_jobs.html", {
        "user": user, "rows": rows, "custs": custs, "orders": orders, "patients": patients,
        "checks": checks,
        "f_customer": customer_id, "page_title": "Lab Job Queue",
        **shop_context(request, db, user, "labForm"),
        "customers": list(custs.values())})


@router.post("/lab/jobs")
async def lab_job_create(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    data = await bind(request, LabJob, [
        "customer_id", "sale_id", "rx_summary", "lab_name", "promised_on",
    ])
    if not data.get("customer_id"):
        raise HTTPException(400, "customer required")
    promised = data.get("promised_on")
    if isinstance(promised, str):
        from ..web import parse_date
        data["promised_on"] = parse_date(promised)
    shop_id = posted_shop_id(request, db, user, (await request.form()).get("shop_id"))
    job = LabJob(number=next_number(db, LabJob, "JOB"), shop_id=shop_id, **data)
    with txn() as t:
        db.add(job)
        db.flush()
        capture(db, job, "insert", t)
    db.commit()
    return redirect("/lab/jobs")


@router.post("/lab/jobs/{jid}/status")
async def lab_job_status(jid: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    form = await request.form()
    job = db.get(LabJob, jid)
    if not job:
        raise HTTPException(404)
    _may_work_on(db, user, job)
    from ..services.orders import set_lab_status
    try:
        set_lab_status(db, job, str(form.get("status") or job.status))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(str(form.get("back") or "/lab/jobs"))


def _may_work_on(db: Session, user, job: LabJob) -> None:
    """A head office lab job is head office's; a shop's job is that shop's."""
    if job.lab_shop_id:
        from ..services.stock_requests import is_head_office_user
        if not is_head_office_user(user) and user.role != "admin" and user.shop_id != job.lab_shop_id:
            raise HTTPException(403, "This job is made at the head office lab.")
    else:
        require_shop(user, job.shop_id)


def _num(v):
    v = str(v or "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        raise HTTPException(400, "enter the lensometer readings as numbers")


@router.post("/lab/jobs/{jid}/check")
async def lab_job_check(jid: int, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    """The final check of the finished glasses: lensometer readings against
    what was ordered, and by eye. Pass sends them on; fail sends them back."""
    from ..services import quality
    job = db.get(LabJob, jid)
    if not job:
        raise HTTPException(404)
    _may_work_on(db, user, job)
    form = await request.form()
    measured = {eye: {k: _num(form.get(f"{eye}_{k}")) for k in ("sph", "cyl", "axis", "add")}
                for eye in ("od", "os")}
    measured["pd"] = _num(form.get("pd"))
    try:
        quality.outward(db, job, measured=measured, ticks=form.getlist("tick"),
                        passed=form.get("result") == "pass", reason=form.get("reason", ""),
                        remake=str(form.get("remake") or "lenses"), wasted=bool(form.get("wasted")),
                        user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(str(form.get("back") or "/lab/jobs"))


# -------------------------------------------------------------- warranty
@router.get("/warranty")
def warranty_list(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    rows = db.execute(select(Warranty).order_by(Warranty.id.desc()).limit(200)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "warranty.html", {
        "user": user, "rows": rows, "custs": custs,
        "page_title": "Warranties",
    })


@router.post("/warranty/register")
async def warranty_register(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    form = await request.form()
    sale_id = int(form.get("sale_id", 0) or 0)
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404, "sale not found")
    kind = form.get("kind", "frame")
    months = int(form.get("months", 12) or 12)
    w = Warranty(sale_id=sale.id, customer_id=sale.customer_id or 0,
                 shop_id=sale.shop_id, kind=kind, months=months,
                 start_on=sale.created_at,
                 expires_on=sale.created_at + timedelta(days=months * 30))
    with txn() as t:
        db.add(w)
        db.flush()
        capture(db, w, "insert", t)
    db.commit()
    return redirect("/warranty")


@router.post("/warranty/{wid}/claim")
async def warranty_claim(wid: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    w = db.get(Warranty, wid)
    if not w:
        raise HTTPException(404)
    if w.status != "active":
        raise HTTPException(400, f"warranty is {w.status}")
    if w.expires_on and w.expires_on < datetime.utcnow():
        w.status = "expired"
        db.commit()
        raise HTTPException(400, "warranty expired")
    w.status = "claimed"
    db.commit()
    return redirect("/warranty")


# -------------------------------------------------------------- insurance
@router.get("/insurance")
def insurance_home(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session), customer_id: int = 0):
    providers = db.execute(select(InsuranceProvider)).scalars().all()
    claims = db.execute(select(InsuranceClaim).order_by(InsuranceClaim.id.desc())
                        .limit(100)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "insurance.html", {
        "user": user, "providers": providers, "claims": claims, "custs": custs,
        "f_customer": customer_id, "page_title": "Insurance Claims",
        **shop_context(request, db, user, "claimForm"),
        "customers": list(custs.values())})


@router.post("/insurance/claims")
async def claim_create(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    form = await request.form()
    provider_id = int(form.get("provider_id", 0) or 0)
    sale_id = int(form.get("sale_id", 0) or 0) or None
    provider = db.get(InsuranceProvider, provider_id)
    if not provider:
        raise HTTPException(404, "provider not found")
    billed = float(form.get("billed", 0) or 0)
    patient = round(billed * (1 - (provider.coverage_pct or 0)), 2)
    claim = InsuranceClaim(
        number=next_number(db, InsuranceClaim, "CLM"),
        provider_id=provider_id, customer_id=int(form.get("customer_id", 0) or 0),
        sale_id=sale_id, shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
        billed=billed, patient_share=patient,
        status="submitted",
    )
    with txn() as t:
        db.add(claim)
        db.flush()
        capture(db, claim, "insert", t)
    db.commit()
    return redirect("/insurance")


@router.post("/insurance/claims/{clid}/status")
async def claim_status(clid: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    form = await request.form()
    claim = db.get(InsuranceClaim, clid)
    if not claim:
        raise HTTPException(404)
    claim.status = form.get("status", claim.status)
    if form.get("approved"):
        claim.approved = float(form.get("approved"))
    if claim.status == "paid":
        claim.settled_on = datetime.utcnow()
    db.commit()
    return redirect("/insurance")


# ----------------------------------------------------------- appointments
DAY_START, DAY_END = 9, 19          # diary operating hours
SLOT_MIN = 30                       # minutes per diary row
PURPOSE_COLORS = {                  # diary chip palette (dark chrome background)
    "exam":      ("#0ea5e9", "Eye Exam"),
    "fitting":   ("#34d399", "Fitting"),
    "consult":   ("#f59e0b", "Consultation"),
    "fieldtest": ("#8b5cf6", "Field Test"),
    "pickup":    ("#22d3ee", "Order Pick Up"),
}


def _diary_ctx(db: Session, day: datetime, user, shop_id: int) -> dict:
    """One shop's day. Doctors can work in several shops, so their columns also
    show bookings made elsewhere; the Unassigned column is this shop's only."""
    day_end = day + timedelta(days=1)
    appts = db.execute(
        select(Appointment).where(Appointment.slot >= day, Appointment.slot < day_end)
        .order_by(Appointment.slot)).scalars().all()
    doctors = db.execute(select(Doctor).where(Doctor.active == True)  # noqa: E712
                         .order_by(Doctor.id)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}

    n_slots = (DAY_END - DAY_START) * 60 // SLOT_MIN
    slots = [day.replace(hour=DAY_START, minute=0) + timedelta(minutes=i * SLOT_MIN)
             for i in range(n_slots)]

    # bucket[doctor_key][slot_index] -> appointment; doctor_key "x" = unassigned
    bucket: dict[str, dict[int, Appointment]] = {f"d{d.id}": {} for d in doctors}
    bucket["x"] = {}
    day_offset_min = DAY_START * 60
    doctor_ids = {d.id for d in doctors}
    appts = [a for a in appts if a.shop_id == shop_id or a.doctor_id in doctor_ids]
    for a in appts:
        key = f"d{a.doctor_id}" if a.doctor_id in doctor_ids else "x"
        idx = int(((a.slot - day).total_seconds() // 60 - day_offset_min) // SLOT_MIN)
        if 0 <= idx < n_slots:
            bucket[key][idx] = a

    prev_day = (day - timedelta(days=1)).strftime("%Y-%m-%d")
    next_day = (day + timedelta(days=1)).strftime("%Y-%m-%d")
    return {
        "user": user, "day": day, "slots": slots, "doctors": doctors,
        "bucket": bucket, "custs": custs,
        "appt_count": len(appts),
        "prev_day": prev_day, "next_day": next_day,
        "day_iso": day.strftime("%Y-%m-%d"),
        "purpose_colors": PURPOSE_COLORS,
        "page_title": "Appointment Diary",
    }


@router.get("/appointments/day")
def appointments_day(request: Request, date: str = "",
                     customer_id: int = 0,
                     user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    from ..web import parse_date
    day = (parse_date(date) if date
           else datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
    shop_ctx = shop_context(request, db, user, "quickBook")
    ctx = _diary_ctx(db, day, user, shop_ctx["shop_id"]) | shop_ctx
    ctx["f_customer"] = customer_id
    return render(request, "appointments_day.html", ctx)


@router.get("/appointments")
def appointments(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session), customer_id: int = 0):
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    week_end = today + timedelta(days=7)
    upcoming = db.execute(
        select(Appointment).where(Appointment.slot >= today,
                                  Appointment.slot < week_end)
        .order_by(Appointment.slot)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    doctors = {d.id: d for d in db.execute(select(Doctor)).scalars()}
    return render(request, "appointments.html", {
        "user": user, "rows": upcoming, "custs": custs, "doctors": doctors,
        "f_customer": customer_id,
        "today": today.strftime("%Y-%m-%d"), "page_title": "Appointments",
        **shop_context(request, db, user, "apptForm"),
        "customers": list(custs.values()), "doctors_list": list(doctors.values())})


@router.post("/appointments")
async def appointment_create(request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    _perm(user, "crm")
    form = await request.form()
    cust_id = int(form.get("customer_id", 0) or 0)
    if not cust_id:
        raise HTTPException(400, "customer required")
    slot = datetime.strptime(form.get("slot", ""), "%Y-%m-%dT%H:%M")
    appt = Appointment(customer_id=cust_id,
                       shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
                       doctor_id=int(form["doctor_id"]) if form.get("doctor_id") else None,
                       slot=slot, purpose=form.get("purpose", "exam"),
                       status=form.get("status") or "booked",
                       notes=form.get("notes", ""))
    with txn() as t:
        db.add(appt)
        db.flush()
        capture(db, appt, "insert", t)
    db.commit()
    back = str(form.get("back") or "/appointments")
    if not back.startswith("/") or back.startswith("//"):
        back = "/appointments"
    return redirect(back)


@router.post("/appointments/{aid}/status")
async def appointment_status(aid: int, request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    form = await request.form()
    appt = db.get(Appointment, aid)
    if not appt:
        raise HTTPException(404)
    appt.status = form.get("status", appt.status)
    db.commit()
    back = str(form.get("back") or "/appointments")
    if not back.startswith("/") or back.startswith("//"):
        back = "/appointments"
    return redirect(back)


# ---------------------------------------------------------------- doctors
@router.get("/doctors")
def doctors_list(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    rows = db.execute(select(Doctor)).scalars().all()
    month_start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    exams = db.execute(select(EyeExam).where(EyeExam.exam_date >= month_start)).scalars().all()
    per_doc: dict[int, int] = {}
    for e in exams:
        if e.doctor_id:
            per_doc[e.doctor_id] = per_doc.get(e.doctor_id, 0) + 1
    return render(request, "doctors.html", {
        "user": user, "rows": rows, "per_doc": per_doc,
        # free-text speciality: suggest everything already in use (sorted, unique)
        "specialities": sorted({(d.speciality or "").strip() for d in rows
                                if (d.speciality or "").strip()} |
                               {"optometrist", "ophthalmologist"}),
        "page_title": "Doctors & Clinic",
    })


@router.post("/doctors")
async def doctor_create(request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    data = await bind(request, Doctor, [
        "name", "speciality", "phone", "fee_per_exam", "revenue_share_pct",
        "clinic_days", "shop_id",
    ])
    if not data.get("name"):
        raise HTTPException(400, "name required")
    with txn() as t:
        db.add(Doctor(**data))
        db.flush()
        d = db.execute(select(Doctor).order_by(Doctor.id.desc()).limit(1)).scalar_one()
        capture(db, d, "insert", t)
    db.commit()
    return redirect("/doctors")


# ---------------------------------------------------- medical prescriptions
def _get_or_create_item(db: Session, name: str, kind: str) -> Medicine:
    """Medicine/test master starts empty: names used on prescriptions are
    auto-registered into the master list so future entries autocomplete."""
    name = name.strip()
    row = db.execute(select(Medicine).where(Medicine.name == name)
                     ).scalar_one_or_none()
    if row:
        if row.kind != kind:  # same name used as both: keep first, not fatal
            row.kind = kind
        return row
    row = Medicine(name=name, kind=kind, active=True)
    db.add(row)
    db.flush()
    capture(db, row)
    return row


@router.get("/prescriptions")
def rx_list(request: Request, user=Depends(auth.require_user),
            db: Session = Depends(get_main_session)):
    rows = db.execute(select(MedicalPrescription)
                      .order_by(MedicalPrescription.id.desc()).limit(200)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    doctors = {d.id: d for d in db.execute(select(Doctor)).scalars()}
    counts: dict[int, int] = {}
    for ln in db.execute(select(MedicalPrescriptionLine)).scalars().all():
        counts[ln.prescription_id] = counts.get(ln.prescription_id, 0) + 1
    return render(request, "prescriptions.html", {
        "user": user, "rows": rows, "custs": custs, "doctors": doctors,
        "counts": counts, "page_title": "Medical Prescriptions",
        "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
    })


@router.get("/prescriptions/new")
def rx_new(request: Request, user=Depends(auth.require_user),
           db: Session = Depends(get_main_session)):
    _perm(user, "clinic")
    custs = db.execute(select(Customer).where(Customer.active == True)  # noqa: E712
                       .order_by(Customer.name)).scalars().all()
    doctors = db.execute(select(Doctor).where(Doctor.active == True)).scalars().all()  # noqa: E712
    meds = db.execute(select(Medicine).where(Medicine.active == True)  # noqa: E712
                      .order_by(Medicine.name)).scalars().all()
    exam_id = request.query_params.get("exam_id")
    customer_id = request.query_params.get("customer_id")
    return render(request, "prescription_new.html", {
        "user": user, "custs": custs, "doctors": doctors, "meds": meds,
        **shop_context(request, db, user, "rx-form"),
        "pre_exam": int(exam_id) if exam_id else "",
        "pre_customer": int(customer_id) if customer_id else "",
        "page_title": "New Medical Prescription",
    })


@router.post("/prescriptions/new")
async def rx_create(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    _perm(user, "clinic")
    form = await request.form()
    cust_id = int(form.get("customer_id", 0) or 0)
    if not cust_id:
        raise HTTPException(400, "customer required")
    doctor_id = int(form.get("doctor_id")) if form.get("doctor_id") else None
    exam_id = int(form.get("exam_id")) if form.get("exam_id") else None
    names = form.getlist("item_name")
    kinds = form.getlist("item_kind")
    dosages = form.getlist("dosage")
    freqs = form.getlist("frequency")
    durations = form.getlist("duration_days")
    instrs = form.getlist("instructions")
    lines = []
    for i, nm in enumerate(names):
        nm = str(nm).strip()
        if not nm:
            continue
        kind = str(kinds[i]) if i < len(kinds) and str(kinds[i]) in ("medicine", "test") else "medicine"
        dur = str(durations[i]).strip() if i < len(durations) else ""
        lines.append({
            "name": nm, "kind": kind,
            "dosage": str(dosages[i]).strip() if i < len(dosages) else "",
            "frequency": str(freqs[i]).strip() if i < len(freqs) else "",
            "duration_days": int(dur) if dur.isdigit() else None,
            "instructions": str(instrs[i]).strip() if i < len(instrs) else "",
            "seq": len(lines),
        })
    if not lines:
        raise HTTPException(400, "at least one medicine or test is required")
    rx = MedicalPrescription(
        number=next_number(db, MedicalPrescription, "RX"),
        customer_id=cust_id, doctor_id=doctor_id, exam_id=exam_id,
        shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
        diagnosis=str(form.get("diagnosis", "") or ""),
        notes=str(form.get("notes", "") or ""),
    )
    db.add(rx)
    db.flush()
    capture(db, rx)
    for ln in lines:
        item = _get_or_create_item(db, ln["name"], ln["kind"])
        row = MedicalPrescriptionLine(
            prescription_id=rx.id, medicine_id=item.id,
            item_name=item.name, kind=ln["kind"], dosage=ln["dosage"],
            frequency=ln["frequency"], duration_days=ln["duration_days"],
            instructions=ln["instructions"], seq=ln["seq"],
        )
        db.add(row)
        capture(db, row)
    db.commit()
    return redirect(f"/prescriptions/{rx.id}")


@router.get("/prescriptions/{rx_id}")
def rx_view(rx_id: int, request: Request, user=Depends(auth.require_user),
            db: Session = Depends(get_main_session)):
    rx = db.get(MedicalPrescription, rx_id)
    if not rx:
        raise HTTPException(404)
    lines = db.execute(select(MedicalPrescriptionLine)
                       .where(MedicalPrescriptionLine.prescription_id == rx.id)
                       .order_by(MedicalPrescriptionLine.seq)).scalars().all()
    cust = db.get(Customer, rx.customer_id)
    doctor = db.get(Doctor, rx.doctor_id) if rx.doctor_id else None
    return render(request, "prescription_view.html", {
        "user": user, "rx": rx, "lines": lines, "cust": cust, "doctor": doctor,
        "page_title": f"Prescription {rx.number}",
    })


@router.get("/prescriptions/{rx_id}/print")
def rx_print(rx_id: int, request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session)):
    rx = db.get(MedicalPrescription, rx_id)
    if not rx:
        raise HTTPException(404)
    lines = db.execute(select(MedicalPrescriptionLine)
                       .where(MedicalPrescriptionLine.prescription_id == rx.id)
                       .order_by(MedicalPrescriptionLine.seq)).scalars().all()
    cust = db.get(Customer, rx.customer_id)
    doctor = db.get(Doctor, rx.doctor_id) if rx.doctor_id else None
    return render(request, "prescription_print.html", {
        "user": user, "rx": rx, "lines": lines, "cust": cust, "doctor": doctor,
        "page_title": f"Prescription {rx.number}",
    })
