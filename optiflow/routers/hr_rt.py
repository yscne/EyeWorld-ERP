"""Staff, commissions, transfers (allocation between shops)."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Commission, Freelancer, PayrollRun, Payslip, Product,
                      Sale, Shop, Staff, StockMove, Transfer, TransferLine)
from ..services import commissions as comm_svc
from ..services.common import next_number, stock_by_shop, stock_map
from ..services.sync_capture import capture, txn
from ..web import (render, redirect, bind, parse_lines_json, parse_date,
                   posted_shop_id, require_shop, shop_context)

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


ROLE_CHOICES = ["manager", "sales", "optometrist", "cashier", "purchaser", "lab"]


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
@router.get("/transfers")
def transfers(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Transfer).order_by(Transfer.id.desc()).limit(100)).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    return render(request, "transfers.html", {"user": user, "rows": rows, "shops": shops,
                                              "page_title": "Inter-shop Transfers"})


@router.get("/transfers/new")
def transfer_new(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    products = db.execute(select(Product).where(Product.active == True).order_by(Product.name)).scalars().all()  # noqa: E712
    ctx = shop_context(request, db, user)
    return render(request, "transfer_new.html", {"user": user, **ctx, "products": products,
                                                 "stock": stock_by_shop(db, [s.id for s in ctx["shops"]]),
                                                 "page_title": "New Transfer"})


@router.post("/transfers/new")
async def transfer_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """A user tied to one shop sends only from it, to any other shop."""
    form = await request.form()
    lines = parse_lines_json(form.get("lines"))
    src = posted_shop_id(request, db, user, form.get("from_shop"))
    to_raw = str(form.get("to_shop") or "")
    dest = db.get(Shop, int(to_raw)) if to_raw.isascii() and to_raw.isdigit() else None
    if not dest or not dest.active or dest.id == src:
        raise HTTPException(400, "Pick a different shop to send the goods to.")
    if not lines:
        raise HTTPException(400, "Add at least one product to the transfer.")
    dst = dest.id
    tr = Transfer(number=next_number(db, Transfer, "TRF"),
                  from_shop=src, to_shop=dst, created_by=user.id,
                  note=form.get("note", ""))
    with txn() as t:
        db.add(tr)
        db.flush()
        total = 0.0
        qty_map = stock_map(db, shop_id=src)
        for ln in lines:
            pid = int(ln["product_id"])
            q = float(ln["qty"])
            have = qty_map.get(pid, 0.0)
            if q <= 0 or q > have:
                raise HTTPException(400, f"insufficient stock at source shop for product {pid}")
            qty_map[pid] = have - q
            p = db.get(Product, pid)
            db.add(TransferLine(transfer_id=tr.id, product_id=pid, qty=q, unit_cost=p.cost))
            total += q * p.cost
        capture(db, tr, "insert", t)
    db.commit()
    return redirect("/transfers")


@router.post("/transfers/{tid}/receive")
def transfer_receive(tid: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    tr = db.get(Transfer, tid)
    if not tr or tr.status != "in_transit":
        raise HTTPException(400, "not in transit")
    require_shop(user, tr.to_shop)     # the shop the goods arrive at confirms them
    lines = db.execute(select(TransferLine).where(TransferLine.transfer_id == tid)).scalars().all()
    src_qty = stock_map(db, shop_id=tr.from_shop)
    for ln in lines:
        have = src_qty.get(ln.product_id, 0.0)
        if ln.qty > have + 1e-6:
            raise HTTPException(409, f"insufficient stock at source shop for product {ln.product_id}")
        src_qty[ln.product_id] = have - ln.qty
    with txn() as t:
        for ln in lines:
            db.add(StockMove(product_id=ln.product_id, shop_id=tr.from_shop, qty=-ln.qty,
                             unit_cost=ln.unit_cost, reason="transfer_out",
                             ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
            db.add(StockMove(product_id=ln.product_id, shop_id=tr.to_shop, qty=ln.qty,
                             unit_cost=ln.unit_cost, reason="transfer_in",
                             ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
        tr.status = "received"
        tr.received_at = datetime.utcnow()
        capture(db, tr, "update", t)
        from ..services.stock_requests import transfer_received
        transfer_received(db, tr, t)
    db.commit()
    return redirect("/transfers")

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
