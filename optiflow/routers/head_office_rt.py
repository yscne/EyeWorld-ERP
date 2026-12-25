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
from ..services import notices, purchase_entry
from ..services import returns as returns_svc
from ..services import stock_requests as req_svc
from ..services.common import stock_by_shop
from ..web import (parse_date, parse_lines_json, posted_shop_id, redirect, render, require_shop,
                   shop_context)

router = APIRouter()


def _ho_or_403(user) -> None:
    from ..services import node
    if node.is_shop():
        raise HTTPException(409, "Head office work is done on the main computer.")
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
            # a custom lens shows the code made with its sales order; stock shows its own barcode
            code = (so_line.barcode if so_line is not None and so_line.barcode else "") or (
                (p.item_no or p.barcode or p.sku) if p else "")
            row = {"line": ln, "product": p, "lens": req_svc.lens_text(so_line), "code": code,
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
             "ship": __import__("optiflow.services.supply", fromlist=["shipment_of"]).shipment_of(db, "transfer", r.transfer_id),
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
    from ..models import Franchise, StockCheck
    from ..services import supply
    all_shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    checks = [{"c": c, "p": db.get(Product, c.product_id), "grn": db.get(__import__("optiflow.models", fromlist=["GRN"]).GRN, c.grn_id)}
              for c in db.execute(select(StockCheck).where(StockCheck.status == "waiting")
                                  .order_by(StockCheck.id)).scalars()]
    for x in checks:
        x["supplier"] = db.get(Supplier, x["grn"].supplier_id) if x["grn"] else None
    franchises = list(db.execute(select(Franchise).order_by(Franchise.active.desc(), Franchise.name)).scalars())
    # just received a purchase order: offer its labels
    raw = request.query_params.get("received_po") or ""
    received_po = db.get(PurchaseOrder, int(raw)) if raw.isdigit() else None
    received_grn = received_lens = None
    if received_po is not None:
        from ..models import GRN
        from ..services.barcodes import lens_codes_of
        received_grn = db.execute(select(GRN).where(GRN.po_id == received_po.id)
                                  .order_by(GRN.id.desc())).scalars().first()
        received_lens = any(c.status == "active" for cs in lens_codes_of(db, po_id=received_po.id).values()
                            for c in cs)
    return render(request, "head_office.html", {
        "user": user, "shops": shops, "all_shops": all_shops,
        "received_po": received_po, "received_grn": received_grn, "received_lens": received_lens,
        "labels": req_svc.STATUS_LABEL,
        "suppliers": db.execute(select(Supplier).where(Supplier.active == True)  # noqa: E712
                                .order_by(Supplier.name)).scalars().all(),
        "open_rows": open_rows,
        "incoming": _incoming(db, ho, reqs),
        "outgoing": _outgoing(db, request, all_shops, done=False),
        "arrived": _outgoing(db, request, all_shops, done=True),
        "done_rows": _rows(db, [r for r in reqs if r.status not in req_svc.ACTIVE + ("ordering",)][:30]),
        "returns_waiting": db.execute(select(func.count(MaterialReturn.id)).where(
            MaterialReturn.status == "pending")).scalar() or 0,
        "ho": ho, "at_ho_rows": at_ho, "lab_rows": _lab_rows(db, ho), "checks": checks,
        "goods": _goods_rows(db, ho), "franchises": franchises, "balances": supply.balances(db),
        "cancel_rows": _cancel_rows(db), "bought": request.query_params.get("bought", ""), "chase": _chase_rows(db),
        "stage_labels": __import__("optiflow.services.workflow", fromlist=["LABELS"]).LABELS,
        "pay_methods": __import__("optiflow.services.orders", fromlist=["COLLECT_METHODS"]).COLLECT_METHODS,
        "return_reasons": __import__("optiflow.services.returns", fromlist=["REASONS"]).REASONS,
        "page_title": "Head Office"})


def _incoming(db: Session, ho: Shop, reqs: list[StockRequest]) -> list[dict]:
    """Purchase orders on their way to head office, and who they are for."""
    out = []
    for po in db.execute(select(PurchaseOrder).where(PurchaseOrder.shop_id == ho.id, PurchaseOrder.status.in_(
            ("submitted", "partial"))).order_by(PurchaseOrder.expected_date.is_(None), PurchaseOrder.expected_date,
                                                PurchaseOrder.id)).scalars():
        lines = [{"l": l, "p": db.get(Product, l.product_id)} for l in db.execute(
            select(POLine).where(POLine.po_id == po.id).order_by(POLine.id)).scalars()]
        for_reqs = req_svc.requests_of_po(db, po)
        sup = db.get(Supplier, po.supplier_id)
        out.append({"po": po, "lines": lines, "reqs": for_reqs, "supplier": sup.name if sup else "",
                    "late": bool(po.expected_date and po.expected_date.date() < __import__("datetime").date.today()),
                    "wa": notices.whatsapp_link(db, po, for_reqs[0]) if for_reqs else ""})
    return out


def _outgoing(db: Session, request: Request, all_shops: dict, done: bool) -> list[dict]:
    """Parcels: on their way (done=False) or arrived lately (done=True)."""
    from ..models import Franchise, FranchiseSupply, Shipment
    from ..services import supply
    stmt = select(Shipment).order_by(Shipment.id.desc())
    if not done:
        stmt = stmt.where(Shipment.kind != "return")   # coming back: under To chase
    stmt = stmt.where(Shipment.status == "received").limit(30) if done else stmt.where(
        Shipment.status.in_(("packed", "in_transit")))
    base = _tracking_base(request)
    out = []
    for sh in db.execute(stmt).scalars():
        phone, link, back = "", f"{base}/track/{sh.code}", ""
        if sh.kind == "return":
            o = db.get(SalesOrder, sh.ref_id)
            ref = f"Glasses back from the shop for {o.number}" if o else ""
        elif sh.kind == "franchise":
            s = db.get(FranchiseSupply, sh.ref_id)
            f = db.get(Franchise, s.franchise_id) if s else None
            phone, back, ref = (f.phone if f else ""), (f"/head-office/franchises/{f.id}" if f else ""), (s.number if s else "")
        else:
            tr = db.get(Transfer, sh.ref_id)
            to = all_shops.get(tr.to_shop) if tr else None
            phone, ref = (to.phone if to else ""), (tr.number if tr else "")
        out.append({"sh": sh, "ref": ref, "goods": supply.lines_of(db, sh), "link": link, "back": back,
                    "wa": supply.whatsapp(phone, supply.share_text(sh, link)) if phone else ""})
    return out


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
        if order is not None and order.workflow_stage in ("in_transit_to_branch", "ready_for_pickup", "delivered"):
            continue   # passed and on its way: followed under Parcels out
        from ..services.supply import return_pending
        out.append({"job": job, "order": order, "target": quality.target(db, job),
                    "coming_back": return_pending(db, job.order_id),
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


def _chase_rows(db: Session) -> dict:
    """Head office's To chase list, with what each row needs on screen."""
    from datetime import datetime as _dt
    from ..models import Damage, ParcelProblem, Shipment
    from ..services import supply
    data = supply.to_chase(db)
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    now = _dt.utcnow()
    probs = []
    for pp in data["problems"]:
        sh = db.get(Shipment, pp.shipment_id) if pp.shipment_id else None
        probs.append({"pp": pp, "sh": sh, "p": db.get(Product, pp.product_id) if pp.product_id else None,
                      "order": db.get(SalesOrder, pp.order_id) if pp.order_id else None,
                      "at": shops.get(pp.shop_id), "src": shops.get(pp.from_shop) if pp.from_shop else None,
                      "days": (now - pp.created_at).days})
    rets = []
    for sh in data["returns"]:
        o = db.get(SalesOrder, sh.ref_id)
        rets.append({"sh": sh, "order": o, "days": (now - sh.created_at).days})
    sups = []
    for x in data["suppliers"]:
        po = x["po"]
        sup = db.get(Supplier, po.supplier_id)
        due = [{"p": db.get(Product, pl.product_id), "left": float(pl.qty or 0) - float(pl.received_qty or 0)}
               for pl in db.execute(select(POLine).where(POLine.po_id == po.id)).scalars()
               if float(pl.qty or 0) - float(pl.received_qty or 0) > 1e-9]
        text = (f"Hello, about our order {po.ref_no or po.number}: " + ", ".join(
            f"{d['left']:g} x {d['p'].name if d['p'] else ''}" for d in due) + " still to come. When will it be sent?")
        sups.append({**x, "sup": sup, "due": due,
                     "wa": supply.whatsapp(sup.phone, text) if sup and sup.phone else ""})
    return {"problems": probs, "returns": rets, "suppliers": sups, "count": data["count"],
            "old": any(r["days"] >= 3 for r in probs + rets) or any(x["days"] >= 3 for x in sups),
            "labels": supply.PROBLEM_LABEL, "methods": supply.CLAIM_METHODS}


@router.post("/head-office/problems/{pid}/{action}")
async def problem_action(pid: int, action: str, request: Request, user=Depends(auth.require_perm("transfers")),
                         db: Session = Depends(get_main_session)):
    """Chase a damaged or missing item: claim it from the courier, record the
    courier's answer, mark it found, or write it off."""
    from ..models import ParcelProblem
    from ..services import supply
    _ho_or_403(user)
    pp = db.get(ParcelProblem, pid)
    if not pp:
        raise HTTPException(404)
    form = await request.form()
    try:
        if action == "claim":
            supply.claim(db, pp, amount=form.get("amount"), ref=str(form.get("ref") or ""), user_id=user.id)
        elif action == "paid":
            supply.claim_paid(db, pp, amount=form.get("amount"), method=str(form.get("method") or ""), user_id=user.id)
        elif action == "refused":
            supply.claim_refused(db, pp, why=str(form.get("why") or ""), user_id=user.id)
        elif action == "found":
            supply.found(db, pp, user_id=user.id)
        elif action == "write-off":
            supply.write_off(db, pp, why=str(form.get("why") or ""), user_id=user.id)
        else:
            raise HTTPException(404)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#chase")


@router.post("/head-office/shipments/{sid}/arrived")
def return_arrived(sid: int, user=Depends(auth.require_perm("transfers")), db: Session = Depends(get_main_session)):
    """Glasses sent back by a shop reached head office: they can be checked again."""
    from ..models import Shipment
    from ..services import supply
    _ho_or_403(user)
    sh = db.get(Shipment, sid)
    if not sh or sh.kind != "return":
        raise HTTPException(404)
    if sh.status not in ("packed", "in_transit"):
        raise HTTPException(409, "This parcel has already arrived.")
    supply.received(db, sh, by=user.full_name or user.username)
    db.commit()
    return redirect("/head-office#lab")


@router.post("/head-office/requests/{rid}/unavailable")
async def request_unavailable(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                              db: Session = Depends(get_main_session)):
    """The supplier cannot supply it: off the purchase order, back to head office."""
    def act(req, form):
        req_svc.supplier_cannot(db, req, user_id=user.id, reply=form.get("reply", ""))
    return await _ho_action(request, rid, user, db, act)


@router.post("/head-office/requests/{rid}/send")
async def request_send(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                       db: Session = Depends(get_main_session)):
    def act(req, form):
        raw = str(form.get("from_shop") or "")
        req_svc.send(db, req, from_shop=int(raw) if raw.isdigit() else 0,
                     user_id=user.id, reply=form.get("reply", ""), courier=form.get("courier", ""),
                     courier_ref=form.get("courier_ref", ""))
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
    return redirect("/head-office#incoming")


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
    return redirect(f"/head-office?received_po={po.id}#receiving")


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
    return redirect("/head-office#receiving")


@router.post("/head-office/requests/{rid}/dispatch")
async def request_dispatch(rid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                           db: Session = Depends(get_main_session)):
    """Checked goods leave head office for the shop that asked."""
    _ho_or_403(user)
    req = _req_or_404(db, rid)
    form = await request.form()
    try:
        req_svc.dispatch(db, req, user.id, form.get("courier", ""), form.get("courier_ref", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#outgoing")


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
    return redirect("/head-office#incoming")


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
def requests_page(request: Request, ref: str = "", show: str = "open", user=Depends(auth.require_perm("pos")),
                  db: Session = Depends(get_main_session)):
    """ref: follow one order by its head office reference or order number."""
    from ..services import supply
    if ref.strip() and supply.by_code(db, ref):
        return redirect(f"/track/{supply.by_code(db, ref).code}")
    done = ("received", "rejected", "cancelled")
    show = show if show in ("open", "done", "all") else "open"
    stmt = select(StockRequest).order_by(StockRequest.id.desc()).limit(200)
    if user.shop_id:
        stmt = stmt.where(StockRequest.shop_id == user.shop_id)
    counts = {"open": 0, "done": 0}
    for st, n in db.execute(select(StockRequest.status, func.count()).where(
            StockRequest.shop_id == user.shop_id if user.shop_id else True).group_by(StockRequest.status)).all():
        counts["done" if st in done else "open"] += n
    if show == "open":
        stmt = stmt.where(StockRequest.status.not_in(done))
    elif show == "done":
        stmt = stmt.where(StockRequest.status.in_(done))
    found, direct = req_svc.track(db, ref, user.shop_id) if ref.strip() else ([], [])
    reqs = found if ref.strip() else list(db.execute(stmt).scalars())
    if show == "open" and not ref.strip():
        # late from the supplier first, then the oldest: what needs chasing is on top
        import datetime as _dt
        today = _dt.date.today()
        pos = {p.id: p for p in db.execute(select(PurchaseOrder).where(
            PurchaseOrder.id.in_([r.po_id for r in reqs if r.po_id]))).scalars()}
        late = lambda r: bool(r.status == "ordered" and r.po_id in pos and pos[r.po_id].expected_date  # noqa: E731
                              and pos[r.po_id].expected_date.date() < today)
        reqs.sort(key=lambda r: (not late(r), r.id))
    return render(request, "stock_requests.html", {
        "user": user, "rows": _rows(db, reqs), "ref": ref.strip(), "show": show, "counts": counts,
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
    from ..services import node
    node.require_main("Cancelling a request to head office")   # head office may be buying it right now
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


# ------------------------------------------------- head office stock and parcels
def _ho_shop(db: Session) -> Shop:
    return req_svc.head_office_shop(db)


def _tracking_base(request: Request) -> str:
    """Where a tracking link points: config.yaml tracking.public_url when the
    app is reachable from outside (a franchise opens it on its phone), else
    the address this page was opened on."""
    from .. import config
    base = str((config.load_config().get("tracking") or {}).get("public_url") or "").strip().rstrip("/")
    return base or str(request.base_url).rstrip("/")


def _goods_rows(db: Session, ho: Shop) -> list[dict]:
    """Head office stock: on hand, waiting for its check, set aside for the
    shops, and free to give."""
    from ..services import supply
    from ..services.common import stock_map
    on = stock_map(db, shop_id=ho.id)
    free = req_svc.available_map(db, ho.id)
    wait = supply.waiting(db, ho.id)
    out = []
    for pid, q in on.items():
        if abs(q) < 1e-9 and abs(free.get(pid, 0.0)) < 1e-9:
            continue
        p = db.get(Product, pid)
        if p is None:
            continue
        out.append({"p": p, "on": q, "wait": wait.get(pid, 0.0), "free": max(free.get(pid, 0.0), 0.0),
                    "set_aside": max(q - wait.get(pid, 0.0) - max(free.get(pid, 0.0), 0.0), 0.0)})
    out.sort(key=lambda x: x["p"].name.lower())
    return out


@router.post("/head-office/checks/{cid}")
async def stock_check_save(cid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                           db: Session = Depends(get_main_session)):
    """Head office checks goods bought for its stock: the fine ones can be given out."""
    from ..models import StockCheck
    from ..services import supply
    _ho_or_403(user)
    sc = db.get(StockCheck, cid)
    if not sc:
        raise HTTPException(404)
    form = await request.form()
    ok = sc.qty if form.get("result") == "pass" else form.get("ok_qty")
    try:
        supply.check(db, sc, ok_qty=ok, reason=form.get("reason", ""),
                     return_reason=str(form.get("return_reason") or "defect"),
                     replace=bool(form.get("replace")), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office#receiving")


@router.get("/head-office/buy")
def buy_page(request: Request, user=Depends(auth.require_perm("purchasing")), db: Session = Depends(get_main_session)):
    """Buy from a supplier: for head office's own stock, or for one shop."""
    from ..services import procurement
    _ho_or_403(user)
    products = db.execute(select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    costs = {}
    for p in products:
        last = procurement.last_cost(db, p.id)
        costs[p.id] = round(float(last if last is not None else (p.cost or 0.0)), 2)
    entry = purchase_entry.context(db, PurchaseOrder, products)
    for item in entry["items"]:
        item["cost"] = costs[item["id"]]
    return render(request, "ho_buy.html", {
        "user": user, "ho": _ho_shop(db),
        "shops": [s for s in _active_shops(db) if not s.is_head_office],
        "suppliers": db.execute(select(Supplier).where(Supplier.active == True)  # noqa: E712
                                .order_by(Supplier.name)).scalars().all(),
        **entry,
        "page_title": "Buy from a supplier"})


@router.post("/head-office/buy")
async def buy_save(request: Request, user=Depends(auth.require_perm("purchasing")),
                   db: Session = Depends(get_main_session)):
    from ..services.purchasing import create_po
    from ..services.numbering import next_reference
    from datetime import datetime as _dt
    _ho_or_403(user)
    form = await request.form()
    lines = parse_lines_json(form.get("lines"), what="lines")
    raw = str(form.get("supplier_id") or "")
    sup = db.get(Supplier, int(raw)) if raw.isdigit() else None
    for_shop = str(form.get("for_shop") or "")
    try:
        if not sup:
            raise ValueError("pick the supplier")
        if not lines:
            raise ValueError("add at least one product")
        try:
            expected = parse_date(form.get("expected"))
        except ValueError:
            raise ValueError("enter the expected date as dd/mm/yyyy")
        tracking = str(form.get("tracking") or "")
        made = purchase_entry.resolve_lines(db, lines)
        # one barcode per item per PO, for head office or for a shop alike
        brought = purchase_entry.assign_lots(db, lines, made)
        prefix = purchase_entry.prefix(db, PurchaseOrder, form.get("prefix"))
        if for_shop.isdigit() and int(for_shop) != _ho_shop(db).id:
            # bought for a shop: its request goes through head office, checked, then sent on
            req = req_svc.create_request(db, shop_id=int(for_shop), user_id=user.id,
                                         lines=[{"product_id": ln.get("product_id"), "qty": ln.get("qty")} for ln in lines],
                                         note=str(form.get("note") or "Bought for the shop by head office")[:300])
            costs, details = {}, {}
            for ln, rl in zip(lines, req_svc.lines_of(db, req.id)):
                details[rl.id] = ln
                costs[rl.id] = ln.get("unit_cost")
            po = req_svc.order_together(db, [req], supplier_id=sup.id, user_id=user.id, costs=costs,
                                        expected=expected, tracking=tracking, prefix=prefix, details=details)
        else:
            clean = []
            for ln in lines:
                p = db.get(Product, int(ln.get("product_id") or 0))
                q = float(ln.get("qty") or 0)
                if not p or q <= 0:
                    raise ValueError("every line needs a product and a quantity above 0")
                cost = float(ln.get("unit_cost") if ln.get("unit_cost") not in (None, "") else (p.cost or 0))
                if cost < 0:
                    raise ValueError("a cost cannot be below 0")
                clean.append({**ln, "product_id": p.id, "qty": q, "unit_cost": cost})
            ho = _ho_shop(db)
            po = create_po(db, shop_id=ho.id, supplier_id=sup.id, user_id=user.id, lines=clean, prefix=prefix,
                           note=str(form.get("note") or "For head office stock")[:200], expected=expected)
            from ..services.sync_capture import capture as _cap, txn as _txn
            with _txn() as t:
                po.tracking_no, po.sent_at = tracking.strip()[:80], _dt.utcnow()
                if not po.ref_no:
                    po.ref_no = next_reference(db, ho.id)
                _cap(db, po, "update", t)
        purchase_entry.set_lot_po(db, brought, po)
    except (ValueError, TypeError) as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office?bought={po.id}#incoming")


@router.post("/head-office/shipments/{sid}/courier")
async def shipment_courier(sid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                           db: Session = Depends(get_main_session)):
    from ..models import Shipment
    from ..services import supply
    sh = db.get(Shipment, sid)
    if not sh:
        raise HTTPException(404)
    if sh.kind == "transfer":
        tr = db.get(Transfer, sh.ref_id)
        require_shop(user, tr.from_shop if tr else 0)
    else:
        _ho_or_403(user)
    form = await request.form()
    try:
        supply.hand_to_courier(db, sh, form.get("courier", ""), form.get("courier_ref", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    back = str(form.get("back") or "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else "/head-office#outgoing")


# ---------------------------------------------------------------- franchises
def _franchise_or_404(db: Session, fid: int):
    from ..models import Franchise
    f = db.get(Franchise, fid)
    if not f:
        raise HTTPException(404, "franchise not found")
    return f


@router.post("/head-office/franchises")
async def franchise_add(request: Request, user=Depends(auth.require_perm("transfers")),
                        db: Session = Depends(get_main_session)):
    from ..services import supply
    _ho_or_403(user)
    form = await request.form()
    try:
        f = supply.save_franchise(db, None, form)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/franchises/{f.id}")


@router.get("/head-office/franchises/{fid}")
def franchise_view(fid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                   db: Session = Depends(get_main_session)):
    from ..models import FranchisePayment, FranchiseSupply
    from ..services import supply
    _ho_or_403(user)
    f = _franchise_or_404(db, fid)
    bills = list(db.execute(select(FranchiseSupply).where(FranchiseSupply.franchise_id == f.id)
                            .order_by(FranchiseSupply.id.desc())).scalars())
    pays = list(db.execute(select(FranchisePayment).where(FranchisePayment.franchise_id == f.id)
                           .order_by(FranchisePayment.id.desc())).scalars())
    return render(request, "franchise_view.html", {
        "user": user, "f": f, "bal": supply.balances(db).get(f.id, {"billed": 0, "paid": 0, "owed": 0}),
        "bills": [{"s": s, "sh": supply.shipment_of(db, "franchise", s.id)} for s in bills], "pays": pays,
        "methods": supply.PAY_METHODS, "track_base": _tracking_base(request),
        "page_title": f.name})


@router.post("/head-office/franchises/{fid}")
async def franchise_edit(fid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                         db: Session = Depends(get_main_session)):
    from ..services import supply
    _ho_or_403(user)
    f = _franchise_or_404(db, fid)
    form = await request.form()
    try:
        supply.save_franchise(db, f, form)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/franchises/{f.id}")


@router.post("/head-office/franchises/{fid}/pay")
async def franchise_pay(fid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                        db: Session = Depends(get_main_session)):
    from ..services import supply
    _ho_or_403(user)
    f = _franchise_or_404(db, fid)
    form = await request.form()
    try:
        supply.pay(db, f, amount=form.get("amount"), method=str(form.get("method") or ""),
                   ref=form.get("ref", ""), note=form.get("note", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/franchises/{f.id}#payments")


@router.get("/head-office/franchise-supply/new")
def franchise_supply_new(request: Request, franchise_id: int = 0, user=Depends(auth.require_perm("transfers")),
                         db: Session = Depends(get_main_session)):
    from ..models import Franchise
    _ho_or_403(user)
    ho = _ho_shop(db)
    free = req_svc.available_map(db, ho.id)
    prods = []
    for p in db.execute(select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
                        .order_by(Product.name)).scalars():
        if free.get(p.id, 0.0) > 1e-9:
            prods.append({"id": p.id, "name": p.name, "sku": p.sku, "cost": round(float(p.cost or 0), 2),
                          "free": round(free[p.id], 3), "gst": round(float(p.tax_rate or 0) * 100, 2)})
    franchises = db.execute(select(Franchise).where(Franchise.active == True)  # noqa: E712
                            .order_by(Franchise.name)).scalars().all()
    return render(request, "franchise_supply_new.html", {
        "user": user, "prods": prods, "franchise_id": franchise_id,
        "franchises": [{"id": f.id, "name": f.name, "code": f.code, "markup": f.markup_pct, "place": f.place}
                       for f in franchises],
        "page_title": "Send to a franchise"})


@router.post("/head-office/franchise-supply/new")
async def franchise_supply_save(request: Request, user=Depends(auth.require_perm("transfers")),
                                db: Session = Depends(get_main_session)):
    from ..models import Franchise
    from ..services import supply
    _ho_or_403(user)
    form = await request.form()
    raw = str(form.get("franchise_id") or "")
    f = db.get(Franchise, int(raw)) if raw.isdigit() else None
    try:
        s = supply.supply(db, f, parse_lines_json(form.get("lines"), what="lines"), user_id=user.id,
                          note=form.get("note", ""), courier=form.get("courier", ""),
                          courier_ref=form.get("courier_ref", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/franchises/{s.franchise_id}?sent={s.id}")


@router.get("/head-office/franchise-supply/{sid}/print")
def franchise_supply_print(sid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                           db: Session = Depends(get_main_session)):
    from ..models import Franchise, FranchiseSupply
    from ..services import supply
    from ..services.india import split_gst
    _ho_or_403(user)
    s = db.get(FranchiseSupply, sid)
    if not s:
        raise HTTPException(404)
    f = db.get(Franchise, s.franchise_id)
    ho = _ho_shop(db)
    from .. import config
    company = config.load_config().get("company") or {}
    return render(request, "franchise_supply_print.html", {
        "user": user, "s": s, "f": f, "ho": ho, "company": company, "lines": supply.supply_lines(db, s),
        "gst": split_gst(s.tax, ho.state or company.get("state") or "Kerala", f.state if f else ""),
        "sh": supply.shipment_of(db, "franchise", s.id), "track_base": _tracking_base(request)})


@router.post("/head-office/franchise-supply/{sid}/cancel")
async def franchise_supply_cancel(sid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                                  db: Session = Depends(get_main_session)):
    from ..models import FranchiseSupply
    from ..services import supply
    _ho_or_403(user)
    s = db.get(FranchiseSupply, sid)
    if not s:
        raise HTTPException(404)
    form = await request.form()
    try:
        supply.cancel_supply(db, s, why=form.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/franchises/{s.franchise_id}")


@router.post("/head-office/franchise-supply/{sid}/received")
async def franchise_supply_received(sid: int, request: Request, user=Depends(auth.require_perm("transfers")),
                                    db: Session = Depends(get_main_session)):
    """The franchise said on the phone that it arrived."""
    from ..models import FranchiseSupply
    from ..services import supply
    _ho_or_403(user)
    s = db.get(FranchiseSupply, sid)
    sh = supply.shipment_of(db, "franchise", sid) if s else None
    if not sh:
        raise HTTPException(404)
    form = await request.form()
    if sh.status == "cancelled":
        raise HTTPException(409, "This parcel was cancelled.")
    supply.received(db, sh, by=str(form.get("by") or "the franchise, by phone"), problem=form.get("problem", ""))
    db.commit()
    return redirect(f"/head-office/franchises/{s.franchise_id}")


# ---------------------------------------------------------------- shop accounts
def _buyer_or_404(db: Session, shop_id: int) -> Shop:
    shop = db.get(Shop, shop_id)
    if not shop or shop.is_head_office:
        raise HTTPException(404, "shop not found")
    return shop


@router.get("/head-office/shop-accounts")
def shop_accounts(request: Request, user=Depends(auth.require_perm("transfers")),
                  db: Session = Depends(get_main_session)):
    """What every shop was charged for its stock, has paid and still owes."""
    from ..services import shop_supply
    _ho_or_403(user)
    bal, none = shop_supply.balances(db), {"charged": 0.0, "paid": 0.0, "owed": 0.0}
    rows = [{"shop": s, "b": bal.get(s.id, none)} for s in db.execute(
        select(Shop).where(Shop.is_head_office == False).order_by(Shop.code)).scalars()  # noqa: E712
        if s.active or s.id in bal]
    return render(request, "shop_accounts.html", {
        "user": user, "rows": rows, "total": {k: sum(x["b"][k] for x in rows) for k in none},
        "page_title": "Shop Accounts"})


@router.get("/head-office/shop-accounts/{shop_id}")
def shop_account(shop_id: int, request: Request, user=Depends(auth.require_perm("transfers")),
                 db: Session = Depends(get_main_session)):
    from datetime import datetime as _dt
    from uuid import uuid4
    from ..models import ShopPayment
    from ..services import shop_supply
    _ho_or_403(user)
    shop = _buyer_or_404(db, shop_id)
    return render(request, "shop_account.html", {
        "user": user, "shop": shop, "kind": shop_supply.KINDS[shop_supply.kind_of(shop)],
        "b": shop_supply.balances(db).get(shop.id, {"charged": 0.0, "paid": 0.0, "owed": 0.0}),
        "st": shop_supply.statement(db, shop.id), "methods": shop_supply.PAY_METHODS,
        "pays": list(db.execute(select(ShopPayment).where(ShopPayment.shop_id == shop.id)
                                .order_by(ShopPayment.paid_at.desc(), ShopPayment.id.desc())
                                .limit(shop_supply.SHOWN)).scalars()),
        "by": {u.id: u.full_name or u.username for u in db.execute(select(User)).scalars()},
        "form_id": uuid4().hex, "on": _dt.now().strftime("%Y-%m-%d"),
        "page_title": f"{shop.name}: account with head office"})


@router.post("/head-office/shop-accounts/{shop_id}/pay")
async def shop_account_pay(shop_id: int, request: Request, user=Depends(auth.require_perm("transfers")),
                           db: Session = Depends(get_main_session)):
    from ..services import shop_supply
    _ho_or_403(user)
    shop = _buyer_or_404(db, shop_id)
    form = await request.form()
    try:
        try:
            on = parse_date(form.get("paid_on"))
        except ValueError:
            raise ValueError("enter the payment date as dd/mm/yyyy")
        p = shop_supply.pay(db, shop, amount=form.get("amount"), method=str(form.get("method") or ""),
                            paid_on=on.date() if on else None, ref=form.get("ref", ""), note=form.get("note", ""),
                            user_id=user.id, form_id=str(form.get("form_id") or ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/shop-accounts/{shop.id}?paid={p.id}")


@router.post("/head-office/shop-accounts/{shop_id}/payments/{payment_id}/cancel")
async def shop_payment_cancel(shop_id: int, payment_id: int, request: Request,
                              user=Depends(auth.require_perm("transfers")), db: Session = Depends(get_main_session)):
    from ..models import ShopPayment
    from ..services import shop_supply
    _ho_or_403(user)
    p = db.get(ShopPayment, payment_id)
    if not p or p.shop_id != shop_id:
        raise HTTPException(404, "payment not found")
    form = await request.form()
    try:
        shop_supply.cancel_payment(db, p, why=form.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/head-office/shop-accounts/{shop_id}#payments")


# ------------------------------------------------- tracking (no sign-in needed)
def _public(request: Request, ctx: dict, status: int = 200):
    """The tracking page opens without signing in: no menu, nothing about prices or customers."""
    from ..web import templates
    return templates.TemplateResponse(request, "track.html", ctx, status_code=status)


def _track_ctx(db: Session, sh) -> dict:
    from ..services import supply
    return {"sh": sh, "steps": supply.timeline(db, sh), "lines": supply.lines_of(db, sh),
            "labels": supply.STATUS_LABEL}


@router.get("/track")
def track_find(request: Request, code: str = "", db: Session = Depends(get_main_session)):
    from ..services import supply
    sh = supply.by_code(db, code) if code.strip() else None
    if sh is not None:
        return redirect(f"/track/{sh.code}")
    return _public(request, {"sh": None, "code": code.strip(), "not_found": bool(code.strip())})


@router.get("/track/{code}")
def track_page(code: str, request: Request, db: Session = Depends(get_main_session)):
    from ..services import supply
    sh = supply.by_code(db, code)
    if sh is None:
        return _public(request, {"sh": None, "code": code, "not_found": True}, 404)
    return _public(request, {**_track_ctx(db, sh), "code": sh.code,
                             "confirmed": request.query_params.get("ok") == "1"})


@router.post("/track/{code}/confirm")
async def track_confirm(code: str, request: Request, db: Session = Depends(get_main_session)):
    """A franchise confirms its parcel arrived, from the tracking link."""
    from ..services import supply
    sh = supply.by_code(db, code)
    if sh is None:
        raise HTTPException(404)
    form = await request.form()
    try:
        supply.confirm_by_link(db, sh, name=form.get("name", ""), problem=form.get("problem", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/track/{sh.code}?ok=1")
