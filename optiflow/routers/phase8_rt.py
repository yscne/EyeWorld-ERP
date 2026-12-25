"""Phase 8 router: quotations, split payments/advances, credit notes,
approvals, tasks, camps, corporate, franchise, CL subscriptions, compliance,
funnel, recommendations, try-on, charting endpoints."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..services import india, phase8, pricing
from ..services.sync_capture import capture
from ..web import parse_date, posted_shop_id, render, require_shop, shop_context

router = APIRouter()


# ================================================================== 8C quotations
@router.get("/quotations")
def quotations_page(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Customer, Quotation
    rows = db.execute(select(Quotation).order_by(Quotation.created_at.desc())
                      .limit(200)).scalars().all()
    customers = {c.id: c for c in db.execute(select(Customer)).scalars().all()}
    return render(request, "quotations.html", {
        "user": user, "rows": rows, "customers": customers,
        "page_title": "Quotations"})


@router.get("/quotations/new")
def quotation_new(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session), customer_id: int = 0):
    from ..models import Customer, Product
    customers = db.execute(select(Customer).where(Customer.active == True)  # noqa: E712
                           .order_by(Customer.name)).scalars().all()
    products = db.execute(select(Product).where(Product.active == True)  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    return render(request, "quotation_form.html", {
        "user": user, "customers": customers, "products": products,
        "q": None, "lines": [], "f_customer": customer_id,
        **shop_context(request, db, user, "quoteForm"),
        "page_title": "New Quotation"})


@router.get("/quotations/{qid}")
def quotation_view(qid: int, request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    from ..models import Customer, Product, Quotation, QuotationLine, Shop
    q = db.get(Quotation, qid)
    if not q:
        raise HTTPException(404)
    lines = db.execute(select(QuotationLine).where(
        QuotationLine.quotation_id == qid)).scalars().all()
    products = db.execute(select(Product).where(Product.active == True)  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    cust = db.get(Customer, q.customer_id) if q.customer_id else None
    return render(request, "quotation_form.html", {
        "user": user, "q": q, "lines": lines, "products": products,
        "shop": db.get(Shop, q.shop_id),
        "customers": [cust] if cust else [],
        "page_title": f"Quotation {q.number or q.id}"})


@router.get("/quotations/{qid}/print")
def quotation_print(qid: int, request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Customer, Quotation, QuotationLine
    q = db.get(Quotation, qid)
    if not q:
        raise HTTPException(404)
    lines = db.execute(select(QuotationLine).where(
        QuotationLine.quotation_id == qid)).scalars().all()
    cust = db.get(Customer, q.customer_id) if q.customer_id else None
    return render(request, "quotation_print.html", {
        "user": user, "q": q, "lines": lines, "cust": cust,
        "page_title": f"Print {q.number or q.id}"})


@router.get("/quotations/{qid}/export.xlsx")
def quotation_export(qid: int, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    from ..models import Customer, Quotation, QuotationLine
    from .orders_rt import _doc_workbook, _xlsx_response
    q = db.get(Quotation, qid)
    if not q:
        raise HTTPException(404)
    lines = db.execute(select(QuotationLine).where(
        QuotationLine.quotation_id == qid)).scalars().all()
    cust = db.get(Customer, q.customer_id) if q.customer_id else None
    buf = _doc_workbook("Quotation", q, lines, cust)
    return _xlsx_response(buf, f"quotation-{q.number or q.id}.xlsx")


@router.post("/quotations")
async def quotation_save(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    from ..models import Quotation, QuotationLine, Shop
    form = await request.form()
    qid = int(form.get("id", 0) or 0)
    q = db.get(Quotation, qid) if qid else Quotation()
    if not q:
        raise HTTPException(404, "quotation not found")
    if qid:
        require_shop(user, q.shop_id)
    else:
        shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
        q.shop_id = shop_id
        seq = (db.execute(select(func.count(Quotation.id)).where(
            Quotation.shop_id == shop_id)).scalar() or 0) + 1
        code = db.get(Shop, shop_id).code if db.get(Shop, shop_id) else "SH"
        q.number = f"QT-{code}-{seq:06d}"
        db.add(q)
    q.customer_id = int(form.get("customer_id", 0) or 0) or None
    q.prescription_id = int(form.get("prescription_id", 0) or 0) or None
    q.seller_id = user.id
    q.note = str(form.get("note", "") or "")
    vu = str(form.get("valid_until", "") or "")
    if vu:
        try:
            q.valid_until = parse_date(vu)
        except ValueError:
            pass
    db.flush()  # ensure q.id exists before adding lines
    # lines: arrays product_id[], qty[], price[], discount[]
    pids = form.getlist("product_id")
    qtys = form.getlist("qty")
    prices = form.getlist("price")
    descs = form.getlist("description")
    discs = form.getlist("discount")
    incls = form.getlist("incl_tax")      # "0": quoted before the price became the MRP
    from ..services import discounts
    quoted: dict[int, set] = {}           # prices this quotation already gave
    if q.id:
        for old in db.execute(select(QuotationLine).where(
                QuotationLine.quotation_id == q.id)).scalars().all():
            quoted.setdefault(old.product_id or 0, set()).add(old.price)
            db.delete(old)
    sub = disc_total = tax_total = 0.0
    for i in range(len(pids)):
        try:
            qty = float(qtys[i] or 1)
            price = float(prices[i] or 0)
        except (ValueError, IndexError):
            continue
        if qty <= 0:
            continue
        pid = int(pids[i] or 0) or None
        prod = None
        if pid:
            from ..models import Product
            prod = db.get(Product, pid)
        line_desc = str(descs[i] if i < len(descs) else "") or (prod.name if prod else "Item")
        rate = (prod.tax_rate if prod else 0.0) or 0.0
        try:
            if prod:
                price = discounts.fixed_rate(prod, price, quoted.get(prod.id, ()))
            line_disc = round(float((discs[i] if i < len(discs) else 0) or 0), 2)
            if not 0 <= line_disc <= round(qty * price, 2) + 0.005:
                raise ValueError(f"the discount on {line_desc} must be between 0 and {qty * price:.2f}")
        except ValueError as e:
            db.rollback()
            raise HTTPException(409, str(e)[:1].upper() + str(e)[1:])
        incl = not (i < len(incls) and incls[i] == "0")
        amt = pricing.amounts(qty, price, line_disc, rate, incl)
        def _rxval(f):
            rx = form.get(f"rx_{f}_{i}")
            if rx in (None, ""):
                return None
            try:
                return float(rx)
            except ValueError:
                return None
        tl = QuotationLine(quotation_id=q.id, product_id=pid, description=line_desc,
                           qty=qty, price=price, discount=line_disc, tax_rate=rate, incl_tax=incl,
                           rx_eye=str(form.get(f"rx_eye_{i}", "") or "")[:4],
                           rx_sph=_rxval("sph"), rx_cyl=_rxval("cyl"),
                           rx_axis=_rxval("axis"), rx_add=_rxval("add"),
                           rx_dia=_rxval("dia"), rx_bc=_rxval("bc"))
        db.add(tl)
        sub += amt["net"]
        tax_total += amt["tax"]
    q.subtotal = round(sub, 2)
    q.tax = round(tax_total, 2)
    q.total = round(sub + tax_total, 2)
    db.flush()
    capture(db, q, "update" if qid else "insert")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/quotations/{q.id}", status_code=303)


@router.post("/quotations/{qid}/status")
async def quotation_status(qid: int, request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    from ..models import Quotation
    form = await request.form()
    q = db.get(Quotation, qid)
    if not q:
        raise HTTPException(404)
    require_shop(user, q.shop_id)
    q.status = str(form.get("status", "open"))
    capture(db, q, "update")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(request.headers.get("referer") or "/quotations", status_code=303)


@router.post("/quotations/{qid}/convert")
def quotation_convert(qid: int, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Convert quotation to a completed credit Sale via sales.create_sale() (full GL, AR, COGS, stock)."""
    from ..models import Quotation, QuotationLine
    from ..services import sales as sales_svc
    q = db.get(Quotation, qid)
    if not q or q.sale_id or q.order_id or q.status == "lost":
        raise HTTPException(404, "quotation not found, lost, or already converted")
    require_shop(user, q.shop_id)
    lines = db.execute(select(QuotationLine).where(
        QuotationLine.quotation_id == q.id)).scalars().all()
    items = [
        {"product_id": ln.product_id, "qty": ln.qty, "unit_price": ln.price,
         "discount": ln.discount or 0.0, "tax_rate": ln.tax_rate, "incl_tax": bool(ln.incl_tax),
         "note": (ln.description or "")[:160],
         "rx": {"eye": ln.rx_eye, "sph": ln.rx_sph, "cyl": ln.rx_cyl,
                "axis": ln.rx_axis, "add": ln.rx_add, "dia": ln.rx_dia,
                "bc": ln.rx_bc} if ln.rx_eye else None}
        for ln in lines if ln.product_id and ln.qty > 0
    ]
    if not items:
        raise HTTPException(400, "quotation has no product lines to convert")
    from ..services import discounts
    pct = discounts.cart_pct(db, q.shop_id, items, q.discount or 0.0)
    if pct > discounts.limit_for(user) + discounts.SLACK:
        raise HTTPException(409, f"This quotation gives up to {pct:g}% discount, above your "
                                 f"{discounts.limit_for(user):g}% limit. Convert it to a sales order "
                                 "instead: the order then goes for approval.")
    sale = sales_svc.create_sale(
        db, shop_id=q.shop_id, cashier_id=user.id, items=items,
        payments=[], customer_id=q.customer_id,
        prescription_id=q.prescription_id, discount=q.discount or 0.0,
        seller_id=q.seller_id,
    )
    q.status = "won"
    q.sale_id = sale.id
    db.flush()
    capture(db, q, "update")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/pos/receipt/{sale.id}", status_code=303)


# ================================================================== 8D payments
@router.get("/payments/{sale_id}")
def payments_page(sale_id: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    from ..models import Payment, Sale
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404)
    pays = db.execute(select(Payment).where(
        Payment.sale_id == sale_id)).scalars().all()
    from ..services import orders as order_svc
    return render(request, "payments.html", {
        "user": user, "sale": sale, "pays": pays, "due": order_svc.sale_due(db, sale),
        "methods": ["cash", "card", "wallet", "upi", "transfer"],
        "page_title": f"Payments · {sale.number or sale.id}"})


@router.post("/payments/{sale_id}")
async def payment_add(sale_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Settle an open invoice later: records the Payment, posts the GL side
    (dr cash/bank, cr AR) and advances the Receivable's paid amount."""
    from ..models import Sale
    from ..services import orders as order_svc
    form = await request.form()
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404, "sale not found")
    require_shop(user, sale.shop_id)
    try:
        order_svc.settle_receivable(
            db, sale_id=sale_id, amount=float(form.get("amount", 0) or 0),
            method=str(form.get("method", "cash")),
            reference=str(form.get("reference", "") or ""), user_id=user.id)
    except ValueError as e:
        status = 404 if "not found" in str(e) else 400
        raise HTTPException(status, str(e))
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/payments/{sale_id}", status_code=303)


@router.get("/advances")
def advances_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session), customer_id: int = 0, saved: int = 0):
    from ..models import Customer, CustomerAdvance
    rows = db.execute(select(CustomerAdvance).order_by(
        CustomerAdvance.created_at.desc()).limit(100)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars().all()}
    return render(request, "advances.html", {
        "user": user, "rows": rows, "customers": custs, "f_customer": customer_id,
        "saved": db.get(CustomerAdvance, saved) if saved else None,
        **shop_context(request, db, user, "advForm"),
        "page_title": "Customer Advances"})


@router.post("/advances")
async def advance_add(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Accounted advance collection (cash/bank in vs customer deposits)."""
    from ..services import orders as order_svc
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    try:
        adv = order_svc.add_advance(
            db, shop_id=shop_id,
            customer_id=int(form.get("customer_id", 0) or 0),
            amount=float(form.get("amount", 0) or 0),
            method=form.get("method", "cash"),
            note=str(form.get("note", "") or ""), user_id=user.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/advances?saved={adv.id}", status_code=303)


# ================================================================== 8E credit notes
@router.get("/credit-notes")
def credit_notes_page(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    from ..models import CreditNote, Customer, Sale
    rows = db.execute(select(CreditNote).order_by(
        CreditNote.created_at.desc()).limit(200)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    sales = {s.id: s for s in db.execute(select(Sale)).scalars()}
    return render(request, "credit_notes.html", {
        "user": user, "rows": rows, "custs": custs, "sales": sales,
        "page_title": "Credit Notes / Returns"})


@router.get("/credit-notes/new")
def credit_note_new(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Sale, Customer
    stmt = select(Sale).where(Sale.status.in_(["completed", "partially_refunded"]))
    if user.shop_id:
        stmt = stmt.where(Sale.shop_id == user.shop_id)
    sales = db.execute(stmt.order_by(Sale.created_at.desc()).limit(100)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars()}
    return render(request, "credit_note_form.html", {
        "user": user, "sales": sales, "custs": custs, "page_title": "New Credit Note"})


@router.post("/credit-notes")
async def credit_note_create(request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    from ..models import CreditNote, Sale, Shop
    from ..services.common import validate_narration
    from ..services import accounting
    form = await request.form()
    sale = db.get(Sale, int(form.get("sale_id", 0) or 0))
    if not sale:
        raise HTTPException(400, "sale required")
    require_shop(user, sale.shop_id)
    if sale.ref_sale_id or sale.status == "refunded":
        raise HTTPException(409, "This sale has already been refunded in full.")
    reason = str(form.get("reason", "") or "").strip()
    err = validate_narration(reason, "Return reason")
    if err:
        raise HTTPException(400, err)
    amount = float(form.get("total", 0) or 0)
    if amount <= 0:
        raise HTTPException(400, "Refund amount must be greater than zero.")
    prior_cn = db.execute(
        select(func.coalesce(func.sum(CreditNote.total), 0.0)).where(CreditNote.sale_id == sale.id)
    ).scalar() or 0.0
    if prior_cn + amount > sale.total + 0.01:
        rem = max(sale.total - prior_cn, 0.0)
        raise HTTPException(400, f"Refund amount exceeds remaining refundable balance ({rem:.2f}).")
    tax_part = round(amount * sale.tax / sale.total, 2) if sale.total else 0.0
    rmethod = str(form.get("refund_method", "cash") or "cash")
    cn = CreditNote(shop_id=sale.shop_id, sale_id=sale.id, customer_id=sale.customer_id,
                    reason=reason, subtotal=round(amount - tax_part, 2),
                    tax=tax_part, total=round(amount, 2),
                    refund_method=rmethod,
                    created_by=user.id)
    db.add(cn)
    db.flush()
    shop = db.get(Shop, sale.shop_id)
    cn.number = f"CN-{shop.code if shop else 'SH'}-{cn.id:06d}"
    cr_acc = {"cash": "1100", "bank": "1120", "transfer": "1120", "card": "1110", "upi": "1110", "wallet": "1110", "credit": "1200"}.get(rmethod, "1100")
    je_lines = [("4050", cn.subtotal, 0)]
    if cn.tax > 0.009:
        je_lines.append(("2200", cn.tax, 0))
    je_lines.append((cr_acc, 0, cn.total))
    accounting.post(db, f"Credit note {cn.number} for sale {sale.number or sale.id}",
                    je_lines, source="credit_note", ref_type="credit_note",
                    ref_id=cn.id, ref_uuid=cn.uuid, shop_id=sale.shop_id, user_id=user.id)
    capture(db, cn)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/credit-notes", status_code=303)


# ================================================================== 8F approvals
@router.get("/approvals")
def approvals_page(request: Request, status: str = "pending",
                   user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    from ..models import ApprovalRequest, ApprovalRule
    from ..models import User
    from ..services import discounts
    states = ("approved", "used") if status == "approved" else (status,)
    stmt = select(ApprovalRequest).where(ApprovalRequest.status.in_(states))
    if user.shop_id:
        stmt = stmt.where(ApprovalRequest.shop_id.in_((user.shop_id, 0)))
    rows = db.execute(stmt.order_by(ApprovalRequest.created_at.desc()).limit(200)).scalars().all()
    rules = db.execute(select(ApprovalRule)).scalars().all()
    return render(request, "approvals.html", {
        "user": user, "rows": rows, "rules": rules, "status": status,
        "can": {r.id for r in rows if discounts.may_decide(user, r)
                and (r.requested_by != user.id or user.role == "admin")},
        "who": {u.id: u.full_name or u.username for u in db.execute(select(User)).scalars()},
        "page_title": "Approvals"})


@router.post("/approvals/rules")
async def approval_rule_save(request: Request, user=Depends(auth.require_user),
                             db: Session = Depends(get_main_session)):
    from ..models import ApprovalRule
    if user.role != "admin":
        raise HTTPException(403, "Only an administrator can change the approval rules.")
    form = await request.form()
    rule = ApprovalRule(name=str(form.get("name", "") or "Rule"),
                        trigger=str(form.get("trigger", "discount_pct")),
                        comparator=str(form.get("comparator", ">")),
                        threshold=float(form.get("threshold", 0) or 0),
                        approver_role=str(form.get("approver_role", "manager")))
    db.add(rule)
    db.flush()
    capture(db, rule)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/approvals", status_code=303)


@router.post("/approvals")
async def approval_request_create(request: Request, user=Depends(auth.require_user),
                                  db: Session = Depends(get_main_session)):
    from ..models import ApprovalRequest
    form = await request.form()
    if form.get("trigger") == "discount_pct":
        raise HTTPException(400, "Discount approvals are asked for from the sale itself")
    ar = ApprovalRequest(trigger=str(form.get("trigger", "")),
                         entity=str(form.get("entity", "")),
                         entity_id=int(form.get("entity_id", 0) or 0),
                         shop_id=int(form.get("shop_id", 0) or 0),
                         requested_by=user.id,
                         amount=float(form.get("amount", 0) or 0),
                         detail=str(form.get("detail", "") or ""))
    db.add(ar)
    db.flush()
    capture(db, ar)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/approvals", status_code=303)


@router.post("/approvals/{rid}/decide")
async def approval_decide(rid: int, request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    from ..models import ApprovalRequest
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin or manager can decide approvals")
    form = await request.form()
    ar = db.get(ApprovalRequest, rid)
    if not ar:
        raise HTTPException(404)
    if ar.status != "pending":
        raise HTTPException(409, "Approval request already decided")
    if ar.requested_by == user.id and user.role != "admin":
        raise HTTPException(403, "Requesters cannot approve their own request")
    from ..services import discounts
    if not discounts.may_decide(user, ar):
        raise HTTPException(403, "More than 10% discount needs an admin's approval"
                            if ar.trigger == discounts.TRIGGER and ar.amount > discounts.MANAGER_MAX
                            else "This request is from another shop")
    decision = str(form.get("decision", "approved"))
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "Invalid decision")
    ar.status = decision
    ar.decided_by = user.id
    ar.decided_at = datetime.utcnow()
    capture(db, ar, "update")
    if ar.trigger == discounts.TRIGGER and ar.entity == "sales_order":
        try:
            discounts.decide_order(db, ar, user.id, decision == "approved")
        except ValueError as e:
            db.rollback()
            raise HTTPException(409, str(e))
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/approvals", status_code=303)


# ================================================================== 8G tasks
@router.get("/tasks")
def tasks_page(request: Request, status: str = "open",
               user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    from ..models import Customer, Staff, TaskItem
    q = select(TaskItem).where(TaskItem.status == status)
    rows = db.execute(q.order_by(TaskItem.due_date.asc().nulls_last())
                      .limit(200)).scalars().all()
    staff = db.execute(select(Staff).where(Staff.active == True)).scalars().all()  # noqa: E712
    custs = {c.id: c for c in db.execute(select(Customer)).scalars().all()}
    return render(request, "tasks.html", {
        "user": user, "rows": rows, "staff": staff, "customers": custs,
        "status": status, "page_title": "Tasks & Follow-ups"})


@router.post("/tasks")
async def task_create(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    from ..models import TaskItem
    form = await request.form()
    due = str(form.get("due_date", "") or "")
    t = TaskItem(shop_id=int(form.get("shop_id", 0) or 0),
                 title=str(form.get("title", "") or "Task"),
                 kind=str(form.get("kind", "call")),
                 customer_id=int(form.get("customer_id", 0) or 0) or None,
                 assigned_to=int(form.get("assigned_to", 0) or 0) or None,
                 priority=str(form.get("priority", "normal")),
                 due_date=parse_date(due) if due else None,
                 note=str(form.get("note", "") or ""),
                 created_by=user.id)
    db.add(t)
    db.flush()
    capture(db, t)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/tasks", status_code=303)


@router.post("/tasks/{tid}/close")
async def task_close(tid: int, request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    from ..models import TaskItem
    t = db.get(TaskItem, tid)
    if not t:
        raise HTTPException(404)
    t.status = "done"
    t.closed_at = datetime.utcnow()
    capture(db, t, "update")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/tasks", status_code=303)


# ================================================================== 8O funnel + charts
@router.get("/funnel")
def funnel_page(request: Request, days: int = 90, shop: int = 0,
                user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    from ..models import Shop
    snap = phase8.conversion_funnel(db, datetime.utcnow() - timedelta(days=days),
                                    shop or None)
    staff_rows = phase8.staff_conversion(db, datetime.utcnow() - timedelta(days=days))
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "funnel.html", {
        "user": user, "snap": snap, "staff_rows": staff_rows,
        "shops": shops, "days": days, "shop": shop,
        "page_title": "Conversion Funnel"})


@router.get("/api/funnel/data")
def funnel_api(days: int = 90, shop: int = 0, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    snap = phase8.conversion_funnel(db, datetime.utcnow() - timedelta(days=days),
                                    shop or None)
    return {"stages": [{"label": s["label"], "value": s["value"]} for s in snap["stages"]]}


# ================================================================== 8P corporate
@router.get("/corporate")
def corporate_page(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    from ..models import CorporateAccount, Customer, Sale
    rows = db.execute(select(CorporateAccount).order_by(CorporateAccount.name)).scalars().all()
    stats = {}
    for ca in rows:
        emp_count = len(db.execute(select(Customer.id).where(
            Customer.corporate_id == ca.id)).scalars().all())
        sales_sum = db.execute(select(func.coalesce(func.sum(Sale.total), 0.0))
                               .join(Customer, Sale.customer_id == Customer.id)
                               .where(Customer.corporate_id == ca.id)).scalar() or 0.0
        stats[ca.id] = {"employees": emp_count, "sales": round(sales_sum, 2)}
    return render(request, "corporate.html", {
        "user": user, "rows": rows, "stats": stats,
        "page_title": "Corporate Accounts"})


@router.post("/corporate")
async def corporate_save(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    from ..models import CorporateAccount
    form = await request.form()
    ca = CorporateAccount(name=str(form.get("name", "") or "Account"),
                          kind=str(form.get("kind", "company")),
                          contact_person=str(form.get("contact_person", "") or ""),
                          phone=str(form.get("phone", "") or ""),
                          email=str(form.get("email", "") or ""),
                          address=str(form.get("address", "") or ""),
                          state=str(form.get("state", "Kerala") or "Kerala"),
                          gstin=str(form.get("gstin", "") or ""),
                          discount_pct=float(form.get("discount_pct", 0) or 0),
                          credit_days=int(form.get("credit_days", 30) or 30))
    db.add(ca)
    db.flush()
    capture(db, ca)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/corporate", status_code=303)


# ================================================================== 8Q camps
@router.get("/camps")
def camps_page(request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    from ..models import Camp, CampLead, CorporateAccount
    rows = db.execute(select(Camp).order_by(Camp.start_date.desc())).scalars().all()
    leads = db.execute(select(CampLead).order_by(CampLead.created_at.desc())
                       .limit(300)).scalars().all()
    corps = db.execute(select(CorporateAccount)).scalars().all()
    stats = {}
    for camp in rows:
        cl = [x for x in leads if x.camp_id == camp.id]
        stats[camp.id] = {"leads": len(cl), "converted": sum(1 for x in cl if x.converted)}
    return render(request, "camps.html", {
        "user": user, "rows": rows, "leads": leads, "corps": corps, "stats": stats,
        **shop_context(request, db, user), "page_title": "Eye Camps"})


@router.post("/camps")
async def camp_save(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Camp
    form = await request.form()
    sd = str(form.get("start_date", "") or "")
    ed = str(form.get("end_date", "") or "")
    camp = Camp(name=str(form.get("name", "") or "Camp"),
                kind=str(form.get("kind", "community")),
                shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
                corporate_id=int(form.get("corporate_id", 0) or 0) or None,
                location=str(form.get("location", "") or ""),
                start_date=parse_date(sd) if sd else datetime.utcnow(),
                end_date=parse_date(ed) if ed else None,
                note=str(form.get("note", "") or ""))
    db.add(camp)
    db.flush()
    capture(db, camp)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/camps", status_code=303)


@router.post("/camps/{cid}/leads")
async def camp_lead_add(cid: int, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    from ..models import CampLead
    form = await request.form()
    lead = CampLead(camp_id=cid, name=str(form.get("name", "") or "Lead"),
                    phone=str(form.get("phone", "") or ""),
                    age=int(form.get("age", 0) or 0) or None,
                    vision_note=str(form.get("vision_note", "") or ""),
                    referral_needed=bool(form.get("referral_needed")))
    db.add(lead)
    db.flush()
    capture(db, lead)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/camps", status_code=303)


@router.post("/camps/leads/{lid}/convert")
def camp_lead_convert(lid: int, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Convert a camp lead into a customer (source=camp)."""
    from ..models import CampLead, Customer
    lead = db.get(CampLead, lid)
    if not lead:
        raise HTTPException(404)
    if not lead.converted:
        c = Customer(name=lead.name, phone=lead.phone, source="camp")
        db.add(c)
        db.flush()
        lead.customer_id = c.id
        lead.converted = True
        capture(db, c)
        from ..services.customers import holder_patient
        holder_patient(db, c)
        capture(db, lead, "update")
        db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/customers/{lead.customer_id}", status_code=303)


# ================================================================== 8R franchise
@router.get("/franchise")
def franchise_page(request: Request, month: str = "",
                   user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    from ..models import FranchiseAgreement, Shop
    now = datetime.utcnow()
    year, mon = (int(month[:4]), int(month[5:7])) if len(month) == 7 else (now.year, now.month)
    ags = db.execute(select(FranchiseAgreement).where(
        FranchiseAgreement.active == True)).scalars().all()  # noqa: E712
    royalty_rows = phase8.franchise_royalty(db, year, mon) if ags else []
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "franchise.html", {
        "user": user, "agreements": ags, "royalty_rows": royalty_rows,
        "shops": shops, "year": year, "mon": mon, "month": month,
        "page_title": "Franchise & Royalties"})


@router.post("/franchise")
async def franchise_save(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    from ..models import FranchiseAgreement, Shop
    form = await request.form()
    fa = FranchiseAgreement(shop_id=int(form.get("shop_id", 0) or 0),
                            franchisee_name=str(form.get("franchisee_name", "") or ""),
                            royalty_pct=float(form.get("royalty_pct", 5) or 5),
                            fixed_monthly=float(form.get("fixed_monthly", 0) or 0),
                            marketing_pct=float(form.get("marketing_pct", 0) or 0))
    db.add(fa)
    shop = db.get(Shop, fa.shop_id)
    if shop and form.get("mark_franchise"):
        shop.is_franchise = True
        capture(db, shop, "update")
    db.flush()
    capture(db, fa)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/franchise", status_code=303)


# ================================================================== 8K CL subscriptions
@router.get("/subscriptions")
def subscriptions_page(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session), customer_id: int = 0):
    from ..models import ContactLensSubscription, Customer, Product
    rows = db.execute(select(ContactLensSubscription).order_by(
        ContactLensSubscription.next_due)).scalars().all()
    custs = {c.id: c for c in db.execute(select(Customer)).scalars().all()}
    prods = {p.id: p for p in db.execute(select(Product).where(
        Product.kind == "contact_lens")).scalars().all()}
    due_soon = [r for r in rows if r.status == "active" and r.next_due <= datetime.utcnow() + timedelta(days=14)]
    return render(request, "subscriptions.html", {
        "user": user, "rows": rows, "customers": custs, "prods": prods,
        "f_customer": customer_id, "due_soon": due_soon,
        **shop_context(request, db, user, "subForm"),
        "page_title": "Contact Lens Subscriptions"})


@router.post("/subscriptions")
async def subscription_save(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    from ..models import ContactLensSubscription
    form = await request.form()
    nd = str(form.get("next_due", "") or "")
    sub = ContactLensSubscription(
        customer_id=int(form.get("customer_id", 0) or 0),
        product_id=int(form.get("product_id", 0) or 0),
        shop_id=posted_shop_id(request, db, user, form.get("shop_id")),
        cycle_months=int(form.get("cycle_months", 1) or 1),
        qty_per_cycle=float(form.get("qty_per_cycle", 1) or 1),
        next_due=parse_date(nd) if nd else datetime.utcnow())
    db.add(sub)
    db.flush()
    capture(db, sub)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/subscriptions", status_code=303)


@router.post("/subscriptions/{sid}/status")
async def subscription_status(sid: int, request: Request,
                              user=Depends(auth.require_user),
                              db: Session = Depends(get_main_session)):
    from ..models import ContactLensSubscription
    form = await request.form()
    sub = db.get(ContactLensSubscription, sid)
    if not sub:
        raise HTTPException(404)
    sub.status = str(form.get("status", "paused"))
    capture(db, sub, "update")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/subscriptions", status_code=303)


# ================================================================== 8S recommendations
@router.get("/api/recommendations")
def recommendations_api(customer: int = 0, prescription: int = 0,
                        budget: float = 0.0, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    recs = phase8.recommend_products(db, customer or None, prescription or None,
                                     budget or None)
    return {"items": [{"id": r["product"].id, "sku": r["product"].sku,
                       "name": r["product"].name, "kind": r["product"].kind,
                       "price": r["product"].price,
                       "score": r["score"], "reasons": r["reasons"]} for r in recs]}


@router.get("/recommendations")
def recommendations_page(request: Request, customer: int = 0, budget: float = 0.0,
                         user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    from ..models import Customer
    custs = db.execute(select(Customer).order_by(Customer.name)).scalars().all()
    recs = phase8.recommend_products(db, customer or None, None, budget or None) if customer else []
    return render(request, "recommendations.html", {
        "user": user, "customers": custs, "recs": recs,
        "customer": customer, "budget": budget,
        "page_title": "AI Sales Recommendations"})


# ================================================================== 8U 3D studio
@router.get("/try3d")
def try3d_page(request: Request, product: int = 0,
               user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    from ..models import Product
    rows = db.execute(select(Product).where(
        Product.active == True,  # noqa: E712
        Product.kind.in_(["frame", "contact_lens"]))).scalars().all()
    prod = db.get(Product, product) if product else None
    return render(request, "try3d.html", {
        "user": user, "rows": rows, "prod": prod,
        "page_title": "3D Glasses Studio"})


# ================================================================== 8T try-on
@router.get("/tryon")
def tryon_page(request: Request, customer: int = 0,
               user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    from ..models import Customer, Product
    custs = db.execute(select(Customer).order_by(Customer.name)).scalars().all()
    frames = db.execute(select(Product).where(Product.kind == "frame",
                                              Product.active == True)).scalars().all()  # noqa: E712
    cust = db.get(Customer, customer) if customer else None
    return render(request, "tryon.html", {
        "user": user, "customers": custs, "frames": frames, "cust": cust,
        "page_title": "Photo Try-On & Measurement"})


# ================================================================== 8H calibration
@router.get("/calibrations")
def calibrations_page(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    from ..models import Asset, AssetCalibration
    rows = db.execute(select(AssetCalibration).order_by(
        AssetCalibration.next_due)).scalars().all()
    assets = {a.id: a for a in db.execute(select(Asset)).scalars().all()}
    overdue = [r for r in rows if r.next_due and r.next_due <= datetime.utcnow()]
    return render(request, "calibrations.html", {
        "user": user, "rows": rows, "assets": assets, "overdue": overdue,
        "error": request.query_params.get("error", ""),
        "saved": request.query_params.get("saved", ""),
        "page_title": "Equipment Calibration & AMC"})


@router.post("/calibrations")
async def calibration_save(request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    from fastapi.responses import RedirectResponse
    from ..models import Asset, AssetCalibration
    from ..services.common import validate_narration
    from urllib.parse import quote
    form = await request.form()
    ld = str(form.get("last_done", "") or "")
    nd = str(form.get("next_due", "") or "")
    vendor = str(form.get("vendor", "") or "").strip()
    asset_id = int(form.get("asset_id", 0) or 0)
    cost = float(form.get("cost", 0) or 0)
    note = str(form.get("note", "") or "").strip()
    # ---- data validation (nothing is saved unless every check passes)
    errs = []
    if not asset_id or not db.get(Asset, asset_id):
        errs.append("choose the equipment asset")
    if len(vendor) < 3:
        errs.append("vendor name is required (min. 3 characters)")
    if not ld:
        errs.append('"last done" date is required')
    if not nd:
        errs.append('"next due" date is required')
    if cost < 0:
        errs.append("cost cannot be negative")
    from ..web import parse_date as _pdate
    if ld and nd and _pdate(nd) < _pdate(ld):
        errs.append('"next due" must be on or after "last done"')
    cert = str(form.get("certificate_no", "") or "").strip()
    if note:
        nerr = validate_narration(note, "Note")
        if nerr:
            errs.append(nerr.lower().replace("narration", "note"))
    if errs:
        return RedirectResponse(f"/calibrations?error={quote('; '.join(errs))}",
                                status_code=303)
    rec = AssetCalibration(asset_id=asset_id,
                           kind=str(form.get("kind", "calibration")),
                           vendor=vendor,
                           last_done=parse_date(ld) if ld else None,
                           next_due=parse_date(nd) if nd else None,
                           cost=cost,
                           certificate_no=cert,
                           note=note)
    db.add(rec)
    db.flush()
    capture(db, rec)
    db.commit()
    return RedirectResponse("/calibrations?saved=1", status_code=303)


# ================================================================== 8N compliance
@router.get("/compliance")
def compliance_page(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Asset, AssetCalibration, Shop, Staff, StaffDocument
    soon = datetime.utcnow() + timedelta(days=60)
    docs = db.execute(select(StaffDocument)).scalars().all()
    calib = db.execute(select(AssetCalibration)).scalars().all()
    shops = db.execute(select(Shop)).scalars().all()
    staff_map = {s.id: s for s in db.execute(select(Staff)).scalars().all()}
    asset_map = {a.id: a for a in db.execute(select(Asset)).scalars().all()}
    return render(request, "compliance.html", {
        "user": user, "docs": docs, "calib": calib, "shops": shops,
        "staff_map": staff_map, "asset_map": asset_map, "soon": soon,
        "page_title": "Compliance Register"})


# ================================================================== 8J procurement
@router.get("/procurement")
def procurement_page(request: Request, months: int = 6,
                     user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    score = phase8.supplier_scorecard(db, months)
    stockouts = phase8.predicted_stockouts(db)
    return render(request, "procurement.html", {
        "user": user, "score": score, "stockouts": stockouts, "months": months,
        "page_title": "Procurement Intelligence"})


# ================================================================== 8L duplicates
@router.get("/customers-duplicates")
def duplicates_page(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    groups = phase8.find_duplicate_customers(db)
    return render(request, "duplicates.html", {
        "user": user, "groups": groups, "page_title": "Duplicate Customers"})


@router.post("/customers/merge")
async def customers_merge(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    """Merge source customer into target; re-point history."""
    from ..models import (CampLead, Customer, CustomerAdvance, EyeExam, LabJob,
                          MessageLog, Patient, Prescription, Quotation, Referral, Sale, SalesOrder, Visit)
    form = await request.form()
    keep_id = int(form.get("keep_id", 0) or 0)
    drop_id = int(form.get("drop_id", 0) or 0)
    if not keep_id or not drop_id or keep_id == drop_id:
        raise HTTPException(400, "two different customers required")
    # the dropped account's patients keep their MRD numbers; its holder is now
    # one more person on the kept account
    for p in db.execute(select(Patient).where(Patient.customer_id == drop_id, Patient.relation == "self")).scalars():
        p.relation = "other"
    for model, col in [(Sale, Sale.customer_id), (EyeExam, EyeExam.customer_id),
                       (Prescription, Prescription.customer_id),
                       (Quotation, Quotation.customer_id),
                       (Patient, Patient.customer_id), (Visit, Visit.customer_id),
                       (SalesOrder, SalesOrder.customer_id), (LabJob, LabJob.customer_id),
                       (CustomerAdvance, CustomerAdvance.customer_id),
                       (MessageLog, MessageLog.customer_id),
                       (Referral, Referral.referrer_id),
                       (CampLead, CampLead.customer_id)]:
        try:
            rows = db.execute(select(model).where(col == drop_id)).scalars().all()
            for r in rows:
                setattr(r, col.key, keep_id)
                capture(db, r, "update")
        except Exception:
            db.rollback()
    dropped = db.get(Customer, drop_id)
    if dropped:
        dropped.active = False
        dropped.notes = (dropped.notes or "") + f" [merged into #{keep_id}]"
        capture(db, dropped, "update")
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/customers/{keep_id}", status_code=303)


# ================================================================== 8B GST reports
@router.get("/gst")
def gst_page(request: Request, month: str = "",
             user=Depends(auth.require_user),
             db: Session = Depends(get_main_session)):
    """GSTR-1 style summary for a month (B2C default)."""
    from ..models import Customer, Sale, Shop
    now = datetime.utcnow()
    year, mon = (int(month[:4]), int(month[5:7])) if len(month) == 7 else (now.year, now.month)
    start = datetime(year, mon, 1)
    end = datetime(year + (mon == 12), (mon % 12) + 1, 1)
    sales = db.execute(select(Sale).where(
        Sale.created_at >= start, Sale.created_at < end,
        Sale.status == "completed")).scalars().all()
    shops = {s.id: s for s in db.execute(select(Shop)).scalars().all()}
    cids = {s.customer_id for s in sales if s.customer_id}
    cust_states = {c.id: (getattr(c, "state", "") or "") for c in db.execute(select(Customer).where(Customer.id.in_(cids))).scalars()} if cids else {}
    per_shop = {}
    total_taxable = total_tax = 0.0
    for s in sales:
        taxable = round(s.subtotal, 2)
        shop = shops.get(s.shop_id)
        seller_state = getattr(shop, "state", "Kerala") or "Kerala"
        buyer_state = cust_states.get(s.customer_id) or seller_state
        row = per_shop.setdefault(s.shop_id, {
            "shop": shop, "invoices": 0, "taxable": 0.0, "tax": 0.0,
            "cgst": 0.0, "sgst": 0.0, "igst": 0.0})
        row["invoices"] += 1
        row["taxable"] = round(row["taxable"] + taxable, 2)
        row["tax"] = round(row["tax"] + s.tax, 2)
        split = india.split_gst(s.tax, seller_state, buyer_state)
        row["cgst"] = round(row["cgst"] + split["cgst"], 2)
        row["sgst"] = round(row["sgst"] + split["sgst"], 2)
        row["igst"] = round(row["igst"] + split["igst"], 2)
        total_taxable += taxable
        total_tax += s.tax
    return render(request, "gst.html", {
        "user": user, "per_shop": list(per_shop.values()), "month": f"{year}-{mon:02d}",
        "total_taxable": round(total_taxable, 2), "total_tax": round(total_tax, 2),
        "fy": india.fy_label(year),
        "page_title": "GST Summary (GSTR-1 view)"})
