"""Customers, prescriptions, sales history."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Customer, Patient, Payment, Prescription, Sale, SaleLine,
                      Product, Shop)
from ..services import customers as cust_svc, india, shop_scope
from ..services.sync_capture import capture, txn
from ..web import render, redirect, bind, posted_shop_id, shop_context

router = APIRouter()


@router.get("/customers")
def customers(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from sqlalchemy import func, or_
    from ..models import EyeExam
    q = request.query_params.get("q", "").strip()
    stmt = select(Customer).order_by(Customer.name)
    if q:
        shop_scope.look_up(db, q)
        like = f"%{q}%"
        stmt = stmt.where(or_(Customer.code.ilike(like), cust_svc.matches(q)))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = db.execute(stmt.limit(200)).scalars().all()
    ids = [c.id for c in rows]
    people: dict[int, list] = {}
    for p in db.execute(select(Patient).where(Patient.customer_id.in_(ids), Patient.active == True)  # noqa: E712
                        .order_by(Patient.relation != "self", Patient.id)).scalars():
        people.setdefault(p.customer_id, []).append(p)
    last_test = dict(db.execute(select(EyeExam.customer_id, func.max(EyeExam.exam_date))
                                .where(EyeExam.customer_id.in_(ids)).group_by(EyeExam.customer_id)).all())
    from ..services import customer_app
    return render(request, "customers.html", {
        "in_app": customer_app.with_accounts(db, ids),
        "user": user, "rows": rows, "q": q, "people": people, "last_test": last_test, "total": total,
        "genders": cust_svc.GENDERS, "is_doctor": user.role == "doctor", "page_title": "All Patients"})


@router.get("/api/customers/search")
def customer_search(q: str = "", user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    """Typeahead by name, phone (whatever the punctuation) or MRD number of
    anyone on the account. who: the family members that matched."""
    rows = cust_svc.search(db, q)
    who = cust_svc.found_people(db, rows, q)
    return [{"id": c.id, "name": c.name, "phone": c.phone, "place": c.place,
             "pts": int(c.loyalty_points or 0), "who": who.get(c.id, [])} for c in rows]


@router.get("/api/patients/search")
def patient_search(q: str = "", by: str = "any", user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    """Typeahead for one person: by phone number, MRD number, or anything."""
    return cust_svc.search_patients(db, q, by=by if by in ("phone", "mrd", "name", "any") else "any")


@router.get("/api/patients/{pid}/last-test")
def patient_last_test(pid: int, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """The patient's most recent eye test, to compare or copy on a new one."""
    from ..models import Doctor, EyeExam
    from ..services import clinical
    exam = db.execute(select(EyeExam).where(EyeExam.patient_id == pid)
                      .order_by(EyeExam.exam_date.desc(), EyeExam.id.desc()).limit(1)).scalars().first()
    if not exam:
        return {}
    rx = clinical.prescription_of(db, exam.id)
    optom = db.get(Doctor, exam.optometrist_id) if exam.optometrist_id else None
    keys = ("od_sphere", "od_cylinder", "od_axis", "od_add", "od_va", "os_sphere", "os_cylinder",
            "os_axis", "os_add", "os_va", "pd_distance", "pd_near")
    return {"id": exam.id, "date": exam.exam_date.strftime("%d/%m/%Y"), "rx": rx.number if rx else "",
            "optometrist": optom.name if optom else "", "power": {k: getattr(exam, k) for k in keys}}


def _cust_json(db: Session, c: Customer) -> dict:
    return {"id": c.id, "name": c.name, "phone": c.phone, "place": c.place,
            "pts": int(c.loyalty_points or 0), "patients": cust_svc.patient_list(db, c)}


def _form_date(raw):
    from ..web import parse_date
    try:
        return parse_date(raw)
    except ValueError:
        raise ValueError("enter the date of birth as dd/mm/yyyy")


@router.get("/api/customers/{cid}/patients")
def customer_patients(cid: int, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404, "customer not found")
    return _cust_json(db, cust)


@router.post("/api/customers/quick")
async def customer_quick(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    """New account from the sales order screen, saved without leaving the page."""
    form = await request.form()
    try:
        cust = cust_svc.quick_create(
            db, phone=form.get("phone", ""), name=form.get("name", ""),
            birth_date=_form_date(form.get("birth_date")),
            gender=str(form.get("gender") or ""), place=form.get("place", ""),
            email=form.get("email", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return _cust_json(db, cust)


@router.post("/api/customers/{cid}/patients")
async def patient_add_api(cid: int, request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404, "customer not found")
    form = await request.form()
    try:
        p = cust_svc.add_patient(db, cust, name=form.get("name", ""),
                                 relation=str(form.get("relation") or "other"),
                                 birth_date=_form_date(form.get("birth_date")),
                                 gender=str(form.get("gender") or ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return cust_svc.patient_dict(p)


@router.post("/customers/{cid}/patients")
async def patient_add_form(cid: int, request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    await patient_add_api(cid, request, user, db)
    return redirect(f"/customers/{cid}#patients")


def _safe_next(raw: str) -> str:
    val = (raw or "").strip()
    if val.startswith("/") and not val.startswith("//") and not any(c in val for c in ("\\", "\r", "\n")):
        parts = urlsplit(val)
        if not parts.scheme and not parts.netloc:
            return val
    return ""


def _with_customer_id(url: str, cid: int) -> str:
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "customer_id"]
    params.append(("customer_id", str(cid)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


@router.get("/customers/new")
def customer_new(request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    if user.role == "doctor":  # patients are added at the front desk and the eye test
        return redirect("/customers")
    next_url = _safe_next(request.query_params.get("next", ""))
    return render(request, "customer_new.html", {
        "user": user, "next_url": next_url, "page_title": "New Patient",
        "genders": cust_svc.GENDERS, "places": cust_svc.known_places(db),
    })


def _parse_birth_date(birth_raw: str, age_raw: str):
    from datetime import datetime as _dt
    from ..web import parse_date
    birth_raw = (birth_raw or "").strip()
    if birth_raw:
        return parse_date(birth_raw)
    age_raw = (age_raw or "").strip()
    if age_raw.isdigit():
        yrs = max(0, min(130, int(age_raw)))
        now = _dt.utcnow()
        return _dt(now.year - yrs, 1, 1)
    return None


@router.post("/customers/new")
async def customer_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role == "doctor":
        raise HTTPException(403, "Patients are added at the front desk or the eye test.")
    form = await request.form()
    data = await bind(request, Customer, ["name", "phone", "email", "notes",
                                          "credit_limit", "place"])
    if not data.get("name") or not str(data["name"]).strip():
        raise HTTPException(400, "name required")
    phone = str(data.get("phone", "") or "")
    digits = "".join(ch for ch in phone if ch.isdigit())
    if digits and not (7 <= len(digits) <= 15):
        raise HTTPException(400, "phone looks invalid — enter 7–15 digits")
    data["phone"] = digits
    if digits:
        dup = db.execute(select(Customer).where(Customer.phone == digits)
                         ).scalars().first()
        if dup:
            raise HTTPException(409, f"A customer with this phone already exists: "
                                     f"#{dup.id} {dup.name}")
    try:
        data["birth_date"] = _parse_birth_date(str(form.get("birth_date", "") or ""),
                                               str(form.get("age", "") or ""))
    except ValueError:
        raise HTTPException(400, "enter the date of birth as dd/mm/yyyy")
    gender = str(form.get("gender") or "")
    try:
        cust_svc.need_details(gender=gender, place=data.get("place", ""))
        if not digits:
            raise ValueError("enter the phone number")
        if data["birth_date"] and data["birth_date"] > datetime.utcnow():
            raise ValueError("date of birth cannot be in the future")
    except ValueError as e:
        raise HTTPException(400, str(e))
    data["state"] = india.state_for_place(data.get("place", ""), "Kerala")
    cust = Customer(**data)
    with txn() as t:
        db.add(cust)
        db.flush()
        cust.code = cust.code or f"C{cust.id:05d}"
        capture(db, cust, "insert", t)
        cust_svc.add_patient(db, cust, name=cust.name, relation="self",
                             birth_date=cust.birth_date, gender=gender)
    db.commit()
    next_url = _safe_next(str(form.get("next", "") or ""))
    if next_url:
        return redirect(_with_customer_id(next_url, cust.id))
    return redirect(f"/customers/{cust.id}")


@router.get("/customers/{cid}/edit")
def customer_edit(cid: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404)
    return render(request, "customer_edit.html", {"user": user, "cust": cust,
                                                  "page_title": f"Edit {cust.name}"})


@router.post("/customers/{cid}/edit")
async def customer_edit_save(cid: int, request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    from ..services.sync_capture import capture, txn
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404)
    form = await request.form()
    name = str(form.get("name", "") or "").strip()
    if not name:
        raise HTTPException(400, "name required")
    digits = "".join(ch for ch in str(form.get("phone", "") or "") if ch.isdigit())
    if digits and not (7 <= len(digits) <= 15):
        raise HTTPException(400, "phone looks invalid — enter 7–15 digits")
    if digits:
        dup = db.execute(select(Customer).where(Customer.phone == digits,
                                                Customer.id != cid)).scalars().first()
        if dup:
            raise HTTPException(409, f"Another customer already uses this phone: #{dup.id} {dup.name}")
    cust.name = name
    cust.phone = digits
    cust.email = str(form.get("email", "") or "").strip()
    cust.notes = str(form.get("notes", "") or "")
    cust.credit_limit = float(form.get("credit_limit", 0) or 0)
    cust.place = str(form.get("place", "") or "").strip()[:80]
    cust.state = india.state_for_place(cust.place, cust.state)
    cust.birth_date = _parse_birth_date(str(form.get("birth_date", "") or ""),
                                        str(form.get("age", "") or ""))
    cust.marketing_opt_in = form.get("marketing_opt_in") in ("on", "true", "1")
    cust.preferred_channel = str(form.get("preferred_channel", "") or cust.preferred_channel)
    cust.active = form.get("active") in ("on", "true", "1")
    with txn() as t:
        capture(db, cust, "update", t)
        # the account holder's patient row follows the account
        for p in cust_svc.patients_of(db, cust.id):
            if p.relation == "self":
                p.name, p.birth_date = cust.name, cust.birth_date
                capture(db, p, "update", t)
    db.commit()
    return redirect(f"/customers/{cid}")


@router.get("/customers/{cid}")
def customer_view(cid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404)
    from ..models import (Appointment, ContactLensRx, Doctor, EyeExam,
                          InsuranceClaim, InsuranceProvider, LoyaltyEntry,
                          ServiceTicket, Warranty)
    rx = db.execute(select(Prescription).where(Prescription.customer_id == cid)
                    .order_by(Prescription.id.desc())).scalars().all()
    sales = db.execute(select(Sale).where(Sale.customer_id == cid)
                       .order_by(Sale.id.desc()).limit(50)).scalars().all()
    exams = db.execute(select(EyeExam).where(EyeExam.customer_id == cid)
                       .order_by(EyeExam.id.desc())).scalars().all()
    clrx = db.execute(select(ContactLensRx).where(ContactLensRx.customer_id == cid)
                      .order_by(ContactLensRx.id.desc())).scalars().all()
    tickets = db.execute(select(ServiceTicket).where(ServiceTicket.customer_id == cid)
                         .order_by(ServiceTicket.id.desc()).limit(20)).scalars().all()
    warranties = db.execute(select(Warranty).where(Warranty.customer_id == cid)
                            .order_by(Warranty.id.desc())).scalars().all()
    claims = db.execute(select(InsuranceClaim).where(InsuranceClaim.customer_id == cid)
                        .order_by(InsuranceClaim.id.desc()).limit(20)).scalars().all()
    appointments = db.execute(select(Appointment).where(Appointment.customer_id == cid)
                              .order_by(Appointment.slot.desc()).limit(20)).scalars().all()
    loyalty = db.execute(select(LoyaltyEntry).where(LoyaltyEntry.customer_id == cid)
                         .order_by(LoyaltyEntry.id.desc()).limit(20)).scalars().all()
    doc_names = {d.id: d.name for d in db.execute(select(Doctor)).scalars()}
    ins_names = {p.id: p.name for p in db.execute(select(InsuranceProvider)).scalars()}
    from ..services import customer_app
    app_acct = customer_app.account_of(db, cid)
    return render(request, "customer_view.html", {
        "user": user, "cust": cust, "rx": rx, "sales": sales,
        "exams": exams, "clrx": clrx,
        "prescribed": set(db.execute(select(Prescription.exam_id).where(
            Prescription.customer_id == cid, Prescription.prescribed_at.is_not(None))).scalars()), "tickets": tickets, "warranties": warranties,
        "claims": claims, "appointments": appointments, "loyalty": loyalty,
        "doc_names": doc_names, "ins_names": ins_names,
        "patients": cust_svc.patient_list(db, cust),
        "relations": cust_svc.RELATIONS, "genders": cust_svc.GENDERS,
        "app_acct": app_acct, "app_code": customer_app.live_code(app_acct) if app_acct else "",
        **shop_context(request, db, user),
        "page_title": cust.name,
    })


@router.post("/customers/{cid}/prescription")
async def prescription_add(cid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    data = await bind(request, Prescription, [
        "right_sphere", "right_cylinder", "right_axis", "right_add",
        "left_sphere", "left_cylinder", "left_axis", "left_add", "pd",
        "optometrist", "notes",
    ])
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    cust = db.get(Customer, cid)
    if not cust:
        raise HTTPException(404)
    try:
        patient = cust_svc.resolve_patient(db, cust, form.get("patient_id"))
    except ValueError as e:
        raise HTTPException(409, str(e))
    from ..services.numbering import next_prescription_no
    patient = patient or cust_svc.holder_patient(db, cust)
    rx = Prescription(customer_id=cid, shop_id=shop_id, issued_on=datetime.utcnow(),
                      number=next_prescription_no(db),
                      patient_id=patient.id, **data)
    with txn() as t:
        db.add(rx)
        db.flush()
        capture(db, rx, "insert", t)
    db.commit()
    return redirect(f"/customers/{cid}")


@router.get("/sales")
def sales_history(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Sale).order_by(Sale.id.desc()).limit(200)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "sales.html", {"user": user, "rows": rows, "shops": shops,
                                          "custs": custs, "page_title": "Sales History"})
