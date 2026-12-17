"""Staff, commissions, transfers (allocation between shops)."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Commission, Freelancer, PayrollRun, Payslip, Product,
                      Sale, SalesOrder, Shop, Staff, StockMove, Transfer, TransferLine)
from ..services import commissions as comm_svc
from ..services.common import next_number, stock_by_shop, stock_map
from ..services.sync_capture import capture, txn
from ..web import (render, redirect, bind, parse_lines_json, parse_date,
                   may_use_shop, posted_shop_id, require_shop, shop_context)

router = APIRouter()


@router.get("/staff")
def staff(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Staff).order_by(Staff.name)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    can_hr = auth.has_perm(user, "hr")
    month = datetime.utcnow().strftime("%Y-%m")
    comm = dict(db.execute(
        select(Commission.staff_id, func.sum(Commission.amount))
        .where(Commission.month == month, Commission.payee_type == "staff")
        .group_by(Commission.staff_id)
    ).all())
    unpaid = dict(db.execute(
        select(Commission.staff_id, func.sum(Commission.amount))
        .where(Commission.payee_type == "staff", Commission.paid == False)  # noqa: E712
        .group_by(Commission.staff_id)
    ).all())
    return render(request, "staff.html", {"user": user, "rows": rows, "shops": shops,
                                          "comm": comm, "unpaid": unpaid, "month": month,
                                          "can_hr": can_hr,
                                          "page_title": "Staff, Commissions & Purchasers"})


# ------------------------------------------------------------ employee file
@router.get("/staff/{sid}")
def staff_profile(sid: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    """Employee master file: personal/employment/bank data + payslip history.
    HR-restricted — salary data is visible only to admin/manager/accountant/HR."""
    if not auth.has_perm(user, "hr"):
        raise HTTPException(403, "Employee salary data is restricted to HR roles")
    st = db.get(Staff, sid)
    if not st:
        raise HTTPException(404, "employee not found")
    shop = db.get(Shop, st.shop_id) if st.shop_id else None
    history = db.execute(
        select(Payslip, PayrollRun)
        .join(PayrollRun, Payslip.run_id == PayrollRun.id)
        .where(Payslip.staff_id == sid)
        .order_by(PayrollRun.month.desc(), Payslip.id.desc())
        .limit(36)).all()
    comm_total = db.execute(
        select(func.coalesce(func.sum(Commission.amount), 0.0))
        .where(Commission.staff_id == sid,
               Commission.payee_type == "staff")).scalar()
    comm_paid = db.execute(
        select(func.coalesce(func.sum(Commission.amount), 0.0))
        .where(Commission.staff_id == sid,
               Commission.payee_type == "staff", Commission.paid == True)).scalar()  # noqa: E712
    return render(request, "staff_profile.html", {
        "user": user, "st": st, "shop": shop, "history": history,
        "can_hr": True,
        "comm_total": comm_total, "comm_paid": comm_paid,
        "page_title": f"Employee File — {st.name}"})


ROLE_CHOICES = ["manager", "sales", "consultant", "optometrist", "cashier", "purchaser", "lab"]


@router.post("/staff")
async def staff_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    data = await bind(request, Staff, ["name", "role", "shop_id", "phone", "commission_rate"])
    if data.get("name"):
        if data.get("role") not in ROLE_CHOICES:
            data["role"] = "sales"
        st = Staff(**data)
        with txn() as t:
            db.add(st)
            db.flush()
            capture(db, st, "insert", t)
        db.commit()
    return redirect("/staff")


@router.post("/staff/{sid}/pay-commissions")
def staff_pay(sid: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Ad-hoc payout of a staff member's accrued commissions (expense voucher)."""
    from datetime import datetime as _dt
    try:
        out = comm_svc.pay_staff_commissions(db, staff_id=sid,
                                             month=_dt.utcnow().strftime("%Y-%m"),
                                             user_id=user.id)
        db.commit()
    except ValueError as e:
        raise HTTPException(400, str(e))
    return redirect("/staff")


# ---------------------------------------------------------------- transfers
# who sees what head office charges a shop for a parcel
SEES_PRICE = ("admin", "head_office", "manager", "accountant")


def _may_receive(db: Session, user, tr: Transfer) -> bool:
    """The shop the parcel goes to counts and checks it itself. Head office
    receives what comes to its warehouse; the administrator may stand in."""
    from ..services.stock_requests import is_head_office_user, is_ho_shop
    if tr.status != "in_transit":
        return False
    if user.shop_id:
        return user.shop_id == tr.to_shop
    if user.role == "admin":
        return True
    return is_ho_shop(db, tr.to_shop) and is_head_office_user(user)


@router.get("/transfers")
def transfers(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services import supply
    rows = db.execute(select(Transfer).order_by(Transfer.id.desc()).limit(100)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    return render(request, "transfers.html", {"user": user, "rows": rows, "shops": shops,
                                              "ships": {t.id: supply.shipment_of(db, "transfer", t.id) for t in rows},
                                              "receivable": {t.id for t in rows if _may_receive(db, user, t)},
                                              "can_move": auth.has_perm(user, "transfers"),
                                              "page_title": "Stock moves between shops"})


@router.get("/transfers/new")
def transfer_new(request: Request, user=Depends(auth.require_perm("transfers")), db: Session = Depends(get_main_session)):
    from ..services.stock_requests import available_map
    products = db.execute(select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    ctx = shop_context(request, db, user, stock=True)
    from ..services.stock_requests import head_office_shop, is_head_office_user
    if is_head_office_user(user):      # head office mostly sends from its own warehouse
        ctx["shop_id"] = head_office_shop(db).id
    free = {s.id: {pid: round(q, 3) for pid, q in available_map(db, s.id).items() if q > 1e-9} for s in ctx["shops"]}
    # head office sells what it sends: the price to the shop shows as the parcel is made up
    ho = is_head_office_user(user)
    return render(request, "transfer_new.html", {"user": user, **ctx, "free": free,
                                                 "ho_id": head_office_shop(db).id if ho else 0,
                                                 "rates": {s.id: s.supply_rate or 0 for s in db.execute(select(Shop).where(
                                                     Shop.is_head_office == False)).scalars()} if ho else {},  # noqa: E712
                                                 "prods": [{"id": p.id, "name": p.name, "sku": p.sku,
                                                            **({"cost": float(p.cost or 0)} if ho else {})} for p in products],
                                                 "page_title": "Move stock"})


@router.post("/transfers/new")
async def transfer_create(request: Request, user=Depends(auth.require_perm("transfers")), db: Session = Depends(get_main_session)):
    """A user tied to one shop sends only from it, to any other shop."""
    from ..services import node, supply
    node.require_main("Sending stock to another shop")
    form = await request.form()
    lines = parse_lines_json(form.get("lines"))
    src = posted_shop_id(request, db, user, form.get("from_shop"), stock=True)
    to_raw = str(form.get("to_shop") or "")
    try:
        tr = supply.make_transfer(db, from_shop=src, to_shop=int(to_raw) if to_raw.isascii() and to_raw.isdigit() else 0,
                                  lines=lines, user_id=user.id, note=form.get("note", ""),
                                  courier=form.get("courier", ""), courier_ref=form.get("courier_ref", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    return redirect(f"/transfers/{tr.id}?new=1")


def req_svc_is_ho(db: Session, shop_id: int | None) -> bool:
    from ..services.stock_requests import is_ho_shop
    return is_ho_shop(db, shop_id)


@router.get("/transfers/{tid}")
def transfer_view(tid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services import shop_supply, supply
    from ..services.stock_requests import is_head_office_user
    tr = db.get(Transfer, tid)
    if not tr:
        raise HTTPException(404)
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    sh = supply.shipment_of(db, "transfer", tr.id)
    lines: dict[int, dict] = {}        # one row a product, though part of it may be the shop's own
    for l in db.execute(select(TransferLine).where(TransferLine.transfer_id == tr.id)
                        .order_by(TransferLine.id)).scalars():
        x = lines.setdefault(l.product_id, {"p": db.get(Product, l.product_id), "pid": l.product_id, "qty": 0.0,
                                            "sold": 0.0, "credited": 0.0, "cost": 0.0, "price": None, "value": 0.0})
        x["qty"] += l.qty
        if l.unit_price is not None:
            net = l.qty - float(l.credited_qty or 0.0)
            x["price"], x["cost"] = l.unit_price, l.unit_cost
            x["sold"] += l.qty
            x["credited"] += float(l.credited_qty or 0.0)
            x["value"] += net * l.unit_price
    base = str(request.base_url).rstrip("/")
    from .. import config
    base = str((config.load_config().get("tracking") or {}).get("public_url") or "").strip().rstrip("/") or base
    to = shops.get(tr.to_shop)
    link = f"{base}/track/{sh.code}" if sh else ""
    return render(request, "transfer_view.html", {
        "user": user, "tr": tr, "shops": shops, "sh": sh, "lines": list(lines.values()), "link": link,
        "bill": shop_supply.totals_of(db, tr.id) if user.role in SEES_PRICE else None,
        "sees_cost": is_head_office_user(user),
        "steps": supply.timeline(db, sh) if sh else [],
        "wa": supply.whatsapp(to.phone, supply.share_text(sh, link)) if sh and to and to.phone else "",
        "can_receive": _may_receive(db, user, tr),
        # an order's glasses from head office: a problem sends them back to be remade, not replaced
        "order_parcel": bool(tr.order_id and (o := db.get(SalesOrder, tr.order_id)) and o.shop_id == tr.to_shop
                             and req_svc_is_ho(db, tr.from_shop)),
        "can_send": tr.status == "in_transit" and may_use_shop(user, tr.from_shop) and auth.has_perm(user, "transfers"),
        "page_title": f"Stock move {tr.number}"})


@router.post("/transfers/{tid}/receive")
async def transfer_receive(tid: int, request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    """The shop the goods arrive at counts and checks them, then takes them in."""
    from ..services import supply
    from ..services.stock_requests import is_ho_shop
    tr = db.get(Transfer, tid)
    if not tr or tr.status != "in_transit":
        raise HTTPException(400, "This parcel is not on its way.")
    if not _may_receive(db, user, tr):  # the shop the goods arrive at checks them
        raise HTTPException(403, "The shop the parcel goes to receives and checks it.")
    form = await request.form()
    ok = {int(k[3:]): v for k, v in form.items() if k.startswith("ok_") and k[3:].isdigit()}
    try:
        order = db.get(SalesOrder, tr.order_id) if tr.order_id else None
        if order is not None and order.shop_id == tr.to_shop and is_ho_shop(db, tr.from_shop):
            # an order's parcel from head office: a damaged one goes back to be made again
            from ..services.quality import receive_parcel
            sent = dict(db.execute(select(TransferLine.product_id, func.sum(TransferLine.qty))
                                   .where(TransferLine.transfer_id == tr.id).group_by(TransferLine.product_id)).all())
            bad = any(float(ok.get(pid, q) or 0) < q - 1e-9 for pid, q in sent.items())
            receive_parcel(db, order, intact=not bad, reason=form.get("note", ""), user_id=user.id)
        else:
            supply.receive_checked(db, tr, ok, note=form.get("note", ""), user_id=user.id,
                                   by=user.full_name or user.username,
                                   what="missing" if form.get("what") == "missing" else "damaged",
                                   replace=bool(form.get("replace")))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    back = str(form.get("back") or "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else f"/transfers/{tr.id}")

# ---------------------------------------------------------------- freelancers
@router.get("/freelancers")
def freelancers(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Freelancer).order_by(Freelancer.name)).scalars().all()
    month = datetime.utcnow().strftime("%Y-%m")
    month_comm = dict(db.execute(
        select(Commission.staff_id, func.sum(Commission.amount))
        .where(Commission.payee_type == "freelancer", Commission.month == month)
        .group_by(Commission.staff_id)).all())
    unpaid = dict(db.execute(
        select(Commission.staff_id, func.sum(Commission.amount))
        .where(Commission.payee_type == "freelancer", Commission.paid == False)  # noqa: E712
        .group_by(Commission.staff_id)).all())
    # sale counts attributed to each promoter
    from sqlalchemy import func as _f
    counts = dict(db.execute(
        select(Sale.freelancer_id, _f.count(Sale.id))
        .where(Sale.freelancer_id.isnot(None))
        .group_by(Sale.freelancer_id)).all())
    return render(request, "freelancers.html", {
        "user": user, "rows": rows, "month": month,
        "month_comm": month_comm, "unpaid": unpaid, "counts": counts,
        "page_title": "Freelance Sales Promoters"})


@router.post("/freelancers")
async def freelancer_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    data = await bind(request, Freelancer, ["name", "phone", "id_number",
                                            "commission_rate", "notes"])
    if data.get("name"):
        n = (db.execute(select(func.count(Freelancer.id))).scalar() or 0) + 1
        fr = Freelancer(**data, code=f"FL-{n:03d}")
        with txn() as t:
            db.add(fr)
            db.flush()
            capture(db, fr, "insert", t)
        db.commit()
    return redirect("/freelancers")


@router.post("/freelancers/{fid}/payout")
def freelancer_payout(fid: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Pay all unpaid incentives of this promoter — posts expense voucher."""
    form_method = "cash"
    try:
        out = comm_svc.pay_freelancer(db, freelancer_id=fid, pay_method=form_method,
                                      user_id=user.id)
        db.commit()
    except ValueError as e:
        raise HTTPException(400, str(e))
    return redirect("/freelancers")


# ======================================================== Phase 7 HR module
@router.get("/hr")
def hr_home(request: Request, user=Depends(auth.require_user),
            db: Session = Depends(get_main_session)):
    """HR hub: leave requests, balances, documents, attendance, loans, EOSB."""
    from ..models import (AttendanceDay, LeaveRequest, StaffDocument, StaffLoan)
    from ..services import phase7
    year = datetime.utcnow().year
    leave_reqs = db.execute(
        select(LeaveRequest, Staff).join(Staff, LeaveRequest.staff_id == Staff.id)
        .order_by(LeaveRequest.created_at.desc()).limit(50)).all()
    balances = phase7.leave_summary(db, year)
    docs = db.execute(
        select(StaffDocument, Staff).join(Staff, StaffDocument.staff_id == Staff.id)
        .order_by(StaffDocument.expires_on).limit(60)).all()
    loans = db.execute(
        select(StaffLoan, Staff).join(Staff, StaffLoan.staff_id == Staff.id)
        .order_by(StaffLoan.id.desc()).limit(30)).all()
    attendance = db.execute(
        select(AttendanceDay, Staff).join(Staff, AttendanceDay.staff_id == Staff.id)
        .order_by(AttendanceDay.day.desc()).limit(50)).all()
    staff_all = db.execute(select(Staff).where(Staff.active == True)  # noqa: E712
                           .order_by(Staff.name)).scalars().all()
    from ..services.phase7 import eosb_for_staff, eosb_months_factor
    eosb = []
    for st in staff_all:
        months = max((datetime.utcnow() - st.joined_on).days // 30, 0) if st.joined_on else 0
        eosb.append({
            "name": st.name,
            "salary_basis": (st.basic_salary or 0.0) + (st.housing_allow or 0.0),
            "years": round(months / 12, 1),
            "factor": eosb_months_factor(months),
            "accrued": round(eosb_for_staff(db, st), 2) if months else 0.0,
        })
    return render(request, "hr_home.html", {
        "user": user, "leave_reqs": leave_reqs, "balances": balances,
        "docs": docs, "loans": loans, "attendance": attendance,
        "staff_all": staff_all, "eosb": eosb, "year": year,
        "today": datetime.utcnow(),
        "today_iso": datetime.utcnow().strftime("%Y-%m-%d"),
        "warn_date": datetime.utcnow() + timedelta(days=60),
        "page_title": "HR Management"})


@router.post("/hr/leave")
async def leave_create(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    from ..models import LeaveRequest
    form = await request.form()
    sid = int(form.get("staff_id", 0) or 0)
    st = db.get(Staff, sid)
    if not st:
        raise HTTPException(404, "employee not found")
    start = parse_date(form.get("start_date"), datetime.utcnow())
    end = parse_date(form.get("end_date") or form.get("start_date"), datetime.utcnow())
    days = max((end - start).days + 1, 1)
    lr = LeaveRequest(staff_id=sid, kind=str(form.get("kind", "annual")),
                      start_date=start, end_date=end, days=days,
                      note=str(form.get("note", "") or ""))
    db.add(lr)
    db.flush()
    capture(db, lr)
    db.commit()
    return redirect("/hr")


@router.post("/hr/leave/{lid}/decide")
async def leave_decide(lid: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    from ..models import LeaveRequest
    form = await request.form()
    lr = db.get(LeaveRequest, lid)
    if not lr:
        raise HTTPException(404)
    decision = str(form.get("decision", "approve"))
    lr.status = "approved" if decision == "approve" else "rejected"
    lr.decided_by = user.id
    db.flush()
    capture(db, lr, "update")
    db.commit()
    return redirect("/hr")


@router.post("/hr/docs")
async def doc_create(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    from ..models import StaffDocument
    form = await request.form()
    sid = int(form.get("staff_id", 0) or 0)
    if not db.get(Staff, sid):
        raise HTTPException(404, "employee not found")
    exp = str(form.get("expires_on") or "")
    sd = StaffDocument(staff_id=sid, doc_type=str(form.get("doc_type", "iqama")),
                       number=str(form.get("number", "") or ""),
                       expires_on=parse_date(exp) if exp else None)
    db.add(sd)
    db.flush()
    capture(db, sd)
    db.commit()
    return redirect("/hr")


@router.post("/hr/attendance")
async def attendance_mark(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    """Mark one day for all active staff in one shot."""
    from ..models import AttendanceDay
    form = await request.form()
    day_raw = str(form.get("day") or datetime.utcnow().date().isoformat())
    day = parse_date(day_raw)
    for st in db.execute(select(Staff).where(Staff.active == True)).scalars().all():  # noqa: E712
        status = str(form.get(f"status_{st.id}", "present") or "present")
        existing = db.execute(select(AttendanceDay).where(
            AttendanceDay.staff_id == st.id, AttendanceDay.day == day)).scalar_one_or_none()
        if existing:
            existing.status = status
            capture(db, existing, "update")
        else:
            row = AttendanceDay(staff_id=st.id, day=day, status=status)
            db.add(row)
            db.flush()
            capture(db, row)
    db.commit()
    return redirect("/hr")


@router.post("/hr/loans")
async def loan_create(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    from ..models import StaffLoan
    form = await request.form()
    sid = int(form.get("staff_id", 0) or 0)
    amount = float(form.get("amount", 0) or 0)
    months = max(int(form.get("months", 1) or 1), 1)
    if not db.get(Staff, sid) or amount <= 0:
        raise HTTPException(400, "valid employee and amount required")
    loan = StaffLoan(staff_id=sid, amount=amount, months=months,
                     monthly_installment=round(amount / months, 2),
                     outstanding=amount,
                     start_month=str(form.get("start_month") or datetime.utcnow().strftime("%Y-%m")))
    db.add(loan)
    db.flush()
    capture(db, loan)
    db.commit()
    return redirect("/hr")


@router.post("/hr/eosb/accrue")
def eosb_accrue(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services import phase7
    phase7.post_eosb_accrual(db, user_id=user.id)
    db.commit()
    return redirect("/hr")


# ----------------------------------------------------------- payslip extras
@router.get("/payslip/{slip_id}/print")
def payslip_print(slip_id: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    """Printable salary slip with earnings/deductions breakdown + YTD."""
    if not auth.has_perm(user, "hr"):
        raise HTTPException(403, "Payslips are restricted to HR roles")
    from ..services import phase7
    slip = db.get(Payslip, slip_id)
    if not slip:
        raise HTTPException(404)
    st = db.get(Staff, slip.staff_id)
    run = db.get(PayrollRun, slip.run_id) if slip.run_id else None
    ytd = phase7.ytd_earnings(db, slip.staff_id, datetime.utcnow().year)
    return render(request, "payslip_print.html", {
        "user": user, "slip": slip, "st": st, "run": run, "ytd": ytd,
        "page_title": f"Payslip {st.name} {run.month if run else ''}"})
