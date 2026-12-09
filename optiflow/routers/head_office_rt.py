"""Head office: shops' stock requests, sending stock out, shop-to-shop moves."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Product, SalesOrder, Shop, StockRequest, User
from ..services import stock_requests as req_svc
from ..services.common import stock_by_shop
from ..web import (parse_lines_json, posted_shop_id, redirect, render, require_shop,
                   shop_context)

router = APIRouter()


def _ho_or_403(db: Session, user) -> Shop:
    ho = req_svc.head_office(db)
    if not ho:
        raise HTTPException(409, "There is no head office yet. Set it up on the Head Office page.")
    if not req_svc.is_head_office_user(user, ho) or not auth.has_perm(user, "transfers"):
        raise HTTPException(403, "Only head office staff can deal with stock requests.")
    return ho


def _req_or_404(db: Session, rid: int) -> StockRequest:
    req = db.get(StockRequest, rid)
    if not req:
        raise HTTPException(404, "request not found")
    return req


def _rows(db: Session, reqs: list[StockRequest]) -> list[dict]:
    """Each request with its lines, product names and stock everywhere."""
    shop_ids = [s.id for s in db.execute(select(Shop).where(Shop.active == True)).scalars()]  # noqa: E712
    stock = stock_by_shop(db, shop_ids)
    users = {u.id: u.full_name or u.username for u in db.execute(select(User)).scalars()}
    out = []
    for r in reqs:
        lines = []
        for ln in req_svc.lines_of(db, r.id):
            p = db.get(Product, ln.product_id)
            lines.append({"line": ln, "product": p,
                          "stock": {sid: stock.get(sid, {}).get(ln.product_id, 0.0) for sid in shop_ids}})
        # locations that could send the whole request right now
        can_send = [sid for sid in shop_ids if sid != r.shop_id and lines and all(
            x["stock"].get(sid, 0.0) + 1e-6 >= x["line"].qty for x in lines)]
        out.append({"req": r, "lines": lines, "can_send": can_send,
                    "order": db.get(SalesOrder, r.order_id) if r.order_id else None,
                    "by": users.get(r.created_by, ""), "handled": users.get(r.handled_by, "")})
    return out


# ------------------------------------------------------------- head office
@router.get("/head-office")
def head_office_page(request: Request, user=Depends(auth.require_perm("transfers")),
                     db: Session = Depends(get_main_session)):
    ho = req_svc.head_office(db)
    shops = list(db.execute(select(Shop).where(Shop.active == True).order_by(Shop.id)).scalars())  # noqa: E712
    ctx = {"user": user, "ho": ho, "shops": shops, "all_shops": {s.id: s for s in shops},
           "labels": req_svc.STATUS_LABEL, "page_title": "Head Office"}
    if not ho:
        return render(request, "head_office.html", {**ctx, "setup": True})
    _ho_or_403(db, user)
    reqs = list(db.execute(select(StockRequest).order_by(StockRequest.id.desc()).limit(300)).scalars())
    open_rows = _rows(db, [r for r in reqs if r.status in req_svc.OPEN])
    open_rows.sort(key=lambda x: x["req"].id)   # oldest first: first come, first served
    return render(request, "head_office.html", {
        **ctx, "setup": False, "open_rows": open_rows,
        "sent_rows": _rows(db, [r for r in reqs if r.status == "sent"]),
        "done_rows": _rows(db, [r for r in reqs if r.status not in req_svc.ACTIVE][:30]),
    })


@router.post("/head-office/setup")
async def head_office_setup(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Only an administrator can set up the head office.")
    form = await request.form()
    raw = str(form.get("shop_id") or "")
    try:
        req_svc.set_head_office(db, shop_id=int(raw) if raw.isdigit() else None,
                                name=form.get("name", ""), address=form.get("address", ""),
                                phone=form.get("phone", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office")


@router.post("/stock-requests/{rid}/send")
async def request_send(rid: int, request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    _ho_or_403(db, user)
    req = _req_or_404(db, rid)
    form = await request.form()
    raw = str(form.get("from_shop") or "")
    try:
        req_svc.send(db, req, from_shop=int(raw) if raw.isdigit() else 0,
                     user_id=user.id, reply=form.get("reply", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office")


@router.post("/stock-requests/{rid}/ordering")
async def request_ordering(rid: int, request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    _ho_or_403(db, user)
    req = _req_or_404(db, rid)
    form = await request.form()
    try:
        req_svc.mark_ordering(db, req, user_id=user.id, reply=form.get("reply", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office")


@router.post("/stock-requests/{rid}/reject")
async def request_reject(rid: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    _ho_or_403(db, user)
    req = _req_or_404(db, rid)
    form = await request.form()
    try:
        req_svc.reject(db, req, user_id=user.id, reply=form.get("reply", ""))
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return redirect("/head-office")


# ------------------------------------------------------------- shop side
@router.get("/stock-requests")
def requests_page(request: Request, user=Depends(auth.require_perm("pos")),
                  db: Session = Depends(get_main_session)):
    ho = req_svc.head_office(db)
    stmt = select(StockRequest).order_by(StockRequest.id.desc()).limit(200)
    if user.shop_id:
        stmt = stmt.where(StockRequest.shop_id == user.shop_id)
    return render(request, "stock_requests.html", {
        "user": user, "ho": ho, "rows": _rows(db, list(db.execute(stmt).scalars())),
        "labels": req_svc.STATUS_LABEL,
        "is_ho": req_svc.is_head_office_user(user, ho),
        "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "page_title": "Stock Requests"})


@router.get("/stock-requests/new")
def request_new(request: Request, user=Depends(auth.require_perm("pos")),
                db: Session = Depends(get_main_session)):
    ho = req_svc.head_office(db)
    if not ho:
        return redirect("/head-office" if user.role == "admin" else "/stock-requests")
    ctx = shop_context(request, db, user, "reqForm")
    ctx["shops"] = [s for s in ctx["shops"] if s.id != ho.id]
    if not ctx["shops"]:
        raise HTTPException(409, "The head office does not request stock from itself.")
    if ctx["shop_id"] == ho.id:
        ctx["shop_id"] = ctx["shops"][0].id
    products = db.execute(select(Product).where(Product.active == True, Product.kind != "service")  # noqa: E712
                          .order_by(Product.name)).scalars().all()
    others = db.execute(select(Shop).where(Shop.active == True).order_by(Shop.id)).scalars().all()  # noqa: E712
    return render(request, "stock_request_new.html", {
        "user": user, **ctx, "ho": ho, "others": others,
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
def request_cancel(rid: int, user=Depends(auth.require_user),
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
