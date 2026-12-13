"""Head office: the warehouse and the person who answers every shop's stock
requests, orders from suppliers (several requests on one PO), checks what
arrives, runs the lab's final check, dispatches to the shops and moves stock
between shops. Shops ask on Stock Requests."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (Customer, MaterialReturn, Patient, POLine, Product, PurchaseOrder, SalesOrder, SalesOrderLine, Shop,
                      StockRequest, Supplier, Transfer, TransferLine, User)
from ..services import notices
from ..services import returns as returns_svc
from ..services import stock_requests as req_svc
from ..services.common import stock_by_shop
from ..web import (parse_date, parse_lines_json, posted_shop_id, redirect, render, require_shop,
                   shop_context)

router = APIRouter()


def _ho_or_403(user) -> None:
    if not req_svc.is_head_office_user(user):
        raise HTTPException(403, "Only the head office can deal with the shops' stock requests.")


def _req_or_404(db: Session, rid: int) -> StockRequest:
    req = db.get(StockRequest, rid)
    if not req:
        raise HTTPException(404, "request not found")
    return req


def _active_shops(db: Session) -> list[Shop]:
    return list(db.execute(select(Shop).where(Shop.active == True)  # noqa: E712
                           .order_by(Shop.is_head_office.desc(), Shop.id)).scalars())


def _free_stock(db: Session, shop_ids: list[int]) -> dict:
    """Stock each shop can still give: on hand minus what is on its way out."""
    stock = stock_by_shop(db, shop_ids)
    for (sid, pid), q in req_svc.in_transit_out(db).items():
        if sid in stock:
            stock[sid][pid] = stock[sid].get(pid, 0.0) - q
    return stock


def _rows(db: Session, reqs: list[StockRequest], with_buying: bool = False) -> list[dict]:
    """Each request with its lines, lens powers, free stock in every shop and,
    for the head office, a supplier and cost to order it at."""
    from ..services import procurement
    shop_ids = [s.id for s in _active_shops(db)]
    stock = _free_stock(db, shop_ids)
    users = {u.id: u.full_name or u.username for u in db.execute(select(User)).scalars()}
    out = []
    for r in reqs:
        lines = []
        for ln in req_svc.lines_of(db, r.id):
            p = db.get(Product, ln.product_id)
            so_line = db.get(SalesOrderLine, ln.so_line_id) if ln.so_line_id else None
            row = {"line": ln, "product": p, "lens": req_svc.lens_text(so_line),
                   "stock": {sid: stock.get(sid, {}).get(ln.product_id, 0.0) for sid in shop_ids}}
            if with_buying:
                last = procurement.last_cost(db, ln.product_id)
                row["cost"] = last if last is not None else (p.cost if p else 0.0)
            lines.append(row)
        # shops that could send the whole request right now
        can_send = [sid for sid in shop_ids if sid != r.shop_id and lines and all(
            x["stock"].get(sid, 0.0) + 1e-6 >= x["line"].qty for x in lines)]
        order = db.get(SalesOrder, r.order_id) if r.order_id else None
        cust = db.get(Customer, order.customer_id) if order and order.customer_id else None
        patient = db.get(Patient, order.patient_id) if order and order.patient_id else None
        po = db.get(PurchaseOrder, r.po_id) if r.po_id else None
        sup = db.get(Supplier, po.supplier_id) if po and po.supplier_id else None
        x = {"req": r, "lines": lines, "can_send": can_send, "order": order,
             "customer": cust, "patient": patient,
             "po": po, "po_supplier": sup.name if sup else "",
             "wa": notices.whatsapp_link(db, po, r) if po and po.status != "draft" else "",
             "transfer": db.get(Transfer, r.transfer_id) if r.transfer_id else None,
             "by": users.get(r.created_by, ""), "handled": users.get(r.handled_by, "")}
        if with_buying and lines:
            cands = procurement.supplier_candidates(db, lines[0]["line"].product_id)
            x["supplier_id"] = cands[0].id if cands else None
        out.append(x)
    return out


# ------------------------------------------------------------- head office
@router.get("/head-office")
def head_office_page(request: Request, user=Depends(auth.require_perm("transfers")),
                     db: Session = Depends(get_main_session)):
    _ho_or_403(user)
    shops = _active_shops(db)
    ho = req_svc.head_office_shop(db)
    db.commit()
    reqs = list(db.execute(select(StockRequest).order_by(StockRequest.id.desc()).limit(300)).scalars())
    at_ho = _at_ho_rows(db, [r for r in reqs if r.status == "at_ho"])
    open_rows = _rows(db, [r for r in reqs if r.status in ("pending", "ordering")], with_buying=True)
    open_rows.sort(key=lambda x: x["req"].id)   # oldest first: first come, first served
    moving = list(db.execute(select(Transfer).where(Transfer.status == "in_transit")
                             .order_by(Transfer.id.desc())).scalars())
    tr_lines = {}
    for tl in db.execute(select(TransferLine).where(
            TransferLine.transfer_id.in_([t.id for t in moving] or [0]))).scalars():
        p = db.get(Product, tl.product_id)
        tr_lines.setdefault(tl.transfer_id, []).append(f"{tl.qty:g} × {p.name if p else tl.product_id}")
    return render(request, "head_office.html", {
        "user": user, "shops": shops, "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "labels": req_svc.STATUS_LABEL,
        "suppliers": db.execute(select(Supplier).where(Supplier.active == True)  # noqa: E712
                                .order_by(Supplier.name)).scalars().all(),
        "open_rows": open_rows,
        "way_rows": _rows(db, [r for r in reqs if r.status in ("sent", "ordered")]),
        "done_rows": _rows(db, [r for r in reqs if r.status not in req_svc.ACTIVE + ("ordering",)][:30]),
        "moving": moving, "tr_lines": tr_lines,
        "returns_waiting": db.execute(select(func.count(MaterialReturn.id)).where(
            MaterialReturn.status == "pending")).scalar() or 0,
        "ho": ho, "at_ho_rows": at_ho, "lab_rows": _lab_rows(db, ho),
        "cancel_rows": _cancel_rows(db),
        "stage_labels": __import__("optiflow.services.workflow", fromlist=["LABELS"]).LABELS,
        "pay_methods": __import__("optiflow.services.orders", fromlist=["COLLECT_METHODS"]).COLLECT_METHODS,
        "page_title": "Head Office"})


def _at_ho_rows(db: Session, reqs: list[StockRequest]) -> list[dict]:
    """Goods waiting at head office: their check, and whether they can go on."""
    from ..services import quality
    rows = _rows(db, reqs)
    for x in rows:
        x["checks"] = quality.inward_checks(db, x["req"])
        x["qc"] = quality.inward_state(db, x["req"])
        x["last_qc"] = quality._latest(db, stage="inward", stock_request_id=x["req"].id)
        x["why_not"] = req_svc.dispatchable(db, x["req"])
    return rows


def _lab_rows(db: Session, ho: Shop) -> list[dict]:
    """Glasses being made at the head office lab, and their final check."""
    from ..models import LabJob
    from ..services import quality
    out = []
    for job in db.execute(select(LabJob).where(LabJob.lab_shop_id == ho.id, LabJob.status.in_(
            ("ordered", "surfaced", "edged", "fitted"))).order_by(LabJob.id)).scalars():
        order = db.get(SalesOrder, job.order_id) if job.order_id else None
        out.append({"job": job, "order": order, "target": quality.target(db, job),
                    "customer": db.get(Customer, job.customer_id) if job.customer_id else None,
                    "last": quality._latest(db, stage="outward", lab_job_id=job.id)})
    return out


def _cancel_rows(db: Session) -> list[dict]:
    from ..services import orders as order_svc
    out = []
    for o in db.execute(select(SalesOrder).where(SalesOrder.cancel_state == "pending_ho")
                        .order_by(SalesOrder.id)).scalars():
        out.append({"order": o, "money": order_svc.order_money(db, o),
                    "customer": db.get(Customer, o.customer_id) if o.customer_id else None,
                    "job": order_svc.order_lab_job(db, o.id)})
    return out


async def _ho_action(request: Request, rid: int, user, db: Session, act) -> object:
    _ho_or_403(user)
    req = _req_or_404(db, rid)
    form = await request.form()
    try:
        act(req, form)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office")


@router.post("/head-office/requests/{rid}/send")
async def request_send(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                       db: Session = Depends(get_main_session)):
    def act(req, form):
        raw = str(form.get("from_shop") or "")
        req_svc.send(db, req, from_shop=int(raw) if raw.isdigit() else 0,
                     user_id=user.id, reply=form.get("reply", ""))
    return await _ho_action(request, rid, user, db, act)


@router.post("/head-office/requests/{rid}/order")
async def request_order(rid: int, request: Request, user=Depends(auth.require_perm("purchasing")),
                        db: Session = Depends(get_main_session)):
    def act(req, form):
        raw = str(form.get("supplier_id") or "")
        costs = {}
        for ln in req_svc.lines_of(db, req.id):
            costs[ln.id] = form.get(f"cost_{ln.id}")
        try:
            expected = parse_date(form.get("expected"))
        except ValueError:
            raise ValueError("enter the expected date as dd/mm/yyyy")
        req_svc.order_from_supplier(db, req, supplier_id=int(raw) if raw.isdigit() else 0,
                                    user_id=user.id, costs=costs, expected=expected,
                                    reply=form.get("reply", ""),
                                    tracking=form.get("tracking", ""))
    return await _ho_action(request, rid, user, db, act)


@router.post("/head-office/order-together")
async def order_together(request: Request, user=Depends(auth.require_perm("purchasing")),
                         db: Session = Depends(get_main_session)):
    """Several shops' requests on one purchase order, delivered to head office."""
    _ho_or_403(user)
    form = await request.form()
    ids = [int(v) for v in form.getlist("req_id") if str(v).isdigit()]
    reqs = [r for r in (db.get(StockRequest, i) for i in ids) if r is not None]
    raw = str(form.get("supplier_id") or "")
    try:
        costs = {int(k[5:]): v for k, v in form.items() if k.startswith("cost_") and k[5:].isdigit()}
        try:
            expected = parse_date(form.get("expected"))
        except ValueError:
            raise ValueError("enter the expected date as dd/mm/yyyy")
        req_svc.order_together(db, reqs, supplier_id=int(raw) if raw.isdigit() else 0, user_id=user.id,
                               costs=costs, expected=expected, tracking=form.get("tracking", ""),
                               reply=form.get("reply", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#on-the-way")


@router.post("/head-office/orders/{order_id}/cancel")
async def order_cancel_decide(order_id: int, request: Request, user=Depends(auth.require_perm("transfers")),
                              db: Session = Depends(get_main_session)):
    """Approve a shop's request to cancel an order in progress (keeping a fee
    for cut lenses, refunding the rest) or refuse it."""
    from ..services import aftercare
    _ho_or_403(user)
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    form = await request.form()
    try:
        if form.get("decision") == "approve":
            aftercare.approve_cancel(db, order, fee=form.get("cut_lens_fee") or 0,
                                     method=str(form.get("method") or "cash"), reply=form.get("reply", ""),
                                     user_id=user.id)
        else:
            aftercare.reject_cancel(db, order, form.get("reply", ""), user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#cancellations")


@router.post("/head-office/po/{po_id}/receive")
def po_receive_at_ho(po_id: int, user=Depends(auth.require_perm("purchasing")),
                     db: Session = Depends(get_main_session)):
    """The goods of a purchase order reached the head office warehouse."""
    _ho_or_403(user)
    po = db.get(PurchaseOrder, po_id)
    if not po or not req_svc.is_ho_shop(db, po.shop_id):
        raise HTTPException(404, "purchase order not found")
    try:
        req_svc.receive_po(db, po, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#at-ho")


@router.post("/head-office/requests/{rid}/check")
async def request_check(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                        db: Session = Depends(get_main_session)):
    """The goods check as they reach head office: pass them on, or send them
    back to the supplier and ask for a replacement."""
    from ..services import quality

    def act(req, form):
        failed = {}
        for k, v in form.items():
            if k.startswith("fail_") and k[5:].isdigit() and str(v).strip():
                failed[int(k[5:])] = float(v)
        quality.inward(db, req, passed=form.get("result") == "pass", ticks=form.getlist("tick"),
                       reason=form.get("reason", ""), failed_lines=failed or None, user_id=user.id,
                       return_reason=str(form.get("return_reason") or "defect"))
    _ho_or_403(user)
    req = _req_or_404(db, rid)
    form = await request.form()
    try:
        act(req, form)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#at-ho")


@router.post("/head-office/requests/{rid}/dispatch")
def request_dispatch(rid: int, user=Depends(auth.require_perm("transfers")),
                     db: Session = Depends(get_main_session)):
    """Checked goods leave head office for the shop that asked."""
    _ho_or_403(user)
    req = _req_or_404(db, rid)
    try:
        req_svc.dispatch(db, req, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#on-the-way")


@router.post("/head-office/po/{po_id}/tracking")
async def po_tracking(po_id: int, request: Request, user=Depends(auth.require_perm("purchasing")),
                      db: Session = Depends(get_main_session)):
    """Head office sets or changes a sent PO's expected date and tracking number;
    the shop gets a notice each time."""
    _ho_or_403(user)
    po = db.get(PurchaseOrder, po_id)
    if not po:
        raise HTTPException(404, "purchase order not found")
    form = await request.form()
    try:
        try:
            expected = parse_date(form.get("expected"))
        except ValueError:
            raise ValueError("enter the expected date as dd/mm/yyyy")
        req_svc.update_tracking(db, po, expected=expected, tracking=form.get("tracking", ""),
                                user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#on-the-way")


@router.post("/notices/{nid}/read")
def notice_read(nid: int, request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    from ..models import ShopNotice
    n = db.get(ShopNotice, nid)
    if not n:
        raise HTTPException(404)
    require_shop(user, n.shop_id)
    notices.mark_read(db, n, user.id)
    db.commit()
    # back to the page the notice was read on, only within this app
    base, back = str(request.base_url), request.headers.get("referer") or ""
    return redirect("/" + back[len(base):] if back.startswith(base) else "/")


@router.post("/head-office/requests/{rid}/reject")
async def request_reject(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                         db: Session = Depends(get_main_session)):
    def act(req, form):
        req_svc.reject(db, req, user_id=user.id, reply=form.get("reply", ""))
    return await _ho_action(request, rid, user, db, act)


# ------------------------------------------------------------- shop side
@router.get("/stock-requests")
def requests_page(request: Request, ref: str = "", user=Depends(auth.require_perm("pos")),
                  db: Session = Depends(get_main_session)):
    """ref: follow one order by its head office reference or order number."""
    stmt = select(StockRequest).order_by(StockRequest.id.desc()).limit(200)
    if user.shop_id:
        stmt = stmt.where(StockRequest.shop_id == user.shop_id)
    found, direct = req_svc.track(db, ref, user.shop_id) if ref.strip() else ([], [])
    reqs = found if ref.strip() else list(db.execute(stmt).scalars())
    return render(request, "stock_requests.html", {
        "user": user, "rows": _rows(db, reqs), "ref": ref.strip(),
        "direct": [{"po": po, "supplier": db.get(Supplier, po.supplier_id),
                    "lines": [{"l": l, "p": db.get(Product, l.product_id)} for l in db.execute(
                        select(POLine).where(POLine.po_id == po.id)).scalars()]} for po in direct],
        "can_return": {r.id for r in reqs if r.status == "received" and returns_svc.returnable(db, r)},
        "labels": req_svc.STATUS_LABEL,
        "is_ho": req_svc.is_head_office_user(user),
        "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "page_title": "Stock Requests"})


@router.get("/stock-requests/new")
def request_new(request: Request, user=Depends(auth.require_perm("pos")),
                db: Session = Depends(get_main_session)):
    ctx = shop_context(request, db, user, "reqForm")
    products = db.execute(select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    others = _active_shops(db)
    return render(request, "stock_request_new.html", {
        "user": user, **ctx, "others": others,
        "prods": [{"id": p.id, "name": p.name, "sku": p.sku} for p in products],
        "stock": stock_by_shop(db, [s.id for s in others]),
        "page_title": "New Stock Request"})


@router.post("/stock-requests/new")
async def request_create(request: Request, user=Depends(auth.require_perm("pos")),
                         db: Session = Depends(get_main_session)):
    form = await request.form()
    lines = parse_lines_json(form.get("lines"), what="request lines")
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    raw = str(form.get("from_shop") or "")
    try:
        req_svc.create_request(db, shop_id=shop_id, lines=lines, user_id=user.id,
                               from_shop=int(raw) if raw.isdigit() else None,
                               note=form.get("note", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/stock-requests")


@router.post("/stock-requests/{rid}/cancel")
def request_cancel(rid: int, user=Depends(auth.require_perm("pos")),
                   db: Session = Depends(get_main_session)):
    req = _req_or_404(db, rid)
    require_shop(user, req.shop_id)
    try:
        req_svc.cancel(db, req, user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/stock-requests")


@router.post("/stock-requests/{rid}/receive")
def request_receive(rid: int, user=Depends(auth.require_perm("pos")),
                    db: Session = Depends(get_main_session)):
    """The asking shop confirms its goods arrived, sent from a shop or bought in."""
    req = _req_or_404(db, rid)
    require_shop(user, req.shop_id)
    try:
        req_svc.receive(db, req, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/stock-requests")


@router.post("/orders/{order_id}/request-stock")
def order_request_stock(order_id: int, user=Depends(auth.require_perm("pos")),
                        db: Session = Depends(get_main_session)):
    order = db.get(SalesOrder, order_id)
    if not order:
        raise HTTPException(404)
    require_shop(user, order.shop_id)
    try:
        req = req_svc.request_for_order(db, order, user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    if not req:
        raise HTTPException(409, "Nothing to ask for: the shop has the stock, or it is already requested.")
    db.commit()
    return redirect(f"/orders/{order_id}")
