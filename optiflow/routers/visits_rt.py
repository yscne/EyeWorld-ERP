"""Patient visits: registration, eye test, doctor, shop."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Customer, Doctor, EyeExam, Prescription, Visit
from ..services import customers as cust_svc
from ..services import visits as visit_svc
from ..web import posted_shop_id, redirect, render, require_shop, shop_context

router = APIRouter()


def _clinical(user) -> bool:
    """May record a test or the doctor's findings."""
    return user.role == "manager" or auth.has_perm(user, "clinic")


def _visit(db: Session, user, vid: int) -> Visit:
    visit = db.get(Visit, vid)
    if not visit:
        raise HTTPException(404, "visit not found")
    require_shop(user, visit.shop_id)
    return visit


def _refuse(db: Session, e: ValueError):
    db.rollback()
    raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")


@router.get("/visits")
def visits_page(request: Request, customer_id: int = 0, user=Depends(auth.require_perm("crm")),
                db: Session = Depends(get_main_session)):
    ctx = shop_context(request, db, user, "visitForm")
    ids = [s.id for s in ctx["shops"]]
    open_ = db.execute(select(Visit).where(Visit.shop_id.in_(ids), Visit.stage.in_(visit_svc.OPEN))
                       .order_by(Visit.created_at, Visit.id)).scalars().all()
    closed = db.execute(select(Visit).where(
        Visit.shop_id.in_(ids), Visit.stage.in_(("done", "left")),
        Visit.closed_at >= datetime.utcnow() - timedelta(hours=24)).order_by(Visit.closed_at.desc())).scalars().all()
    cust = db.get(Customer, customer_id) if customer_id else None
    by_stage = {s: [] for s, _ in visit_svc.STAGES}
    for row in visit_svc.rows(db, list(open_)):
        by_stage[row["v"].stage].append(row)
    return render(request, "visits.html", {
        "user": user, **ctx, "stages": visit_svc.STAGES, "by_stage": by_stage,
        "closed": visit_svc.rows(db, list(closed)), "labels": visit_svc.LABEL, "relations": cust_svc.RELATIONS,
        "today": datetime.utcnow().date(),
        "pre": {"id": cust.id, "name": cust.name, "phone": cust.phone, "place": cust.place} if cust else None,
        "places": cust_svc.known_places(db),
        "page_title": "Patient Visits"})


@router.post("/visits")
async def visit_create(request: Request, user=Depends(auth.require_perm("crm")),
                       db: Session = Depends(get_main_session)):
    form = await request.form()
    try:
        visit = visit_svc.register(db, form, user_id=user.id,
                                   shop_id=posted_shop_id(request, db, user, form.get("shop_id")))
    except ValueError as e:
        _refuse(db, e)
    db.commit()
    return redirect(f"/visits/{visit.id}")


@router.get("/visits/{vid}")
def visit_page(vid: int, request: Request, user=Depends(auth.require_perm("crm")),
               db: Session = Depends(get_main_session)):
    visit = _visit(db, user, vid)
    docs = db.execute(select(Doctor).where(Doctor.active == True).order_by(Doctor.name)).scalars().all()  # noqa: E712
    row = visit_svc.rows(db, [visit])[0]
    history = db.execute(select(Prescription).where(
        Prescription.patient_id == visit.patient_id, Prescription.id != (visit.prescription_id or 0))
        .order_by(Prescription.id.desc()).limit(6)).scalars().all()
    return render(request, "visit_view.html", {
        "user": user, **row, "stages": visit_svc.STAGES, "labels": visit_svc.LABEL,
        "exam": db.get(EyeExam, visit.exam_id) if visit.exam_id else None,
        "doctor": db.get(Doctor, visit.doctor_id) if visit.doctor_id else None,
        "doctors": [d for d in docs if d.speciality == "ophthalmologist"] or docs,
        "optoms": [d for d in docs if d.speciality != "ophthalmologist"],
        "history": history, "clinical": _clinical(user),
        "can_test": _clinical(user) and user.role != "doctor", "can_sell": auth.has_perm(user, "pos"),
        "can_prescribe": auth.has_perm(user, "clinic"),
        "age": cust_svc.age_years(row["patient"].birth_date) if row["patient"] else None,
        "genders": cust_svc.GENDERS, "page_title": f"Token {visit.token}"})


@router.post("/visits/{vid}/{action}")
async def visit_step(vid: int, action: str, request: Request, user=Depends(auth.require_perm("crm")),
                     db: Session = Depends(get_main_session)):
    visit = _visit(db, user, vid)
    form = await request.form()
    if action == "test" and (not _clinical(user) or user.role == "doctor"):
        raise HTTPException(403, "The optometrist records the eye test; the doctor prescribes on it.")
    if action == "doctor" and not _clinical(user):
        raise HTTPException(403, "Only the doctor, optometrist, technician or branch manager records this.")
    try:
        if action == "test":
            visit_svc.add_test(db, visit, form)
        elif action == "doctor":
            visit_svc.doctor_done(db, visit, form)
        elif action == "move":
            visit_svc.move(db, visit, str(form.get("stage") or ""))
        else:
            raise HTTPException(404)
    except ValueError as e:
        _refuse(db, e)
    db.commit()
    return redirect("/visits" if visit.stage in ("done", "left") else f"/visits/{visit.id}")
