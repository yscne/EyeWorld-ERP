"""Giving ordered goods back to head office."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import MaterialReturn, Product, StockRequest
from ..services import returns as ret_svc
from ..services import stock_requests as req_svc
from ..services.common import stock_by_shop
from ..web import posted_shop_id, redirect, render, require_shop, shop_context

router = APIRouter()


def _guard(user) -> None:
    if not (auth.has_perm(user, "pos") or req_svc.is_head_office_user(user)):
        raise HTTPException(403, "your account cannot open returns")


def _ret_or_404(db: Session, rid: int) -> MaterialReturn:
    ret = db.get(MaterialReturn, rid)
    if not ret:
        raise HTTPException(404, "return not found")
    return ret


@router.get("/returns")
def returns_page(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    _guard(user)
    ho = req_svc.is_head_office_user(user)
    stmt = select(MaterialReturn).order_by(MaterialReturn.id.desc()).limit(200)
    if user.shop_id:
        stmt = stmt.where(MaterialReturn.shop_id == user.shop_id)
    rets = list(db.execute(stmt).scalars())
    return render(request, "returns.html", {
        "user": user, "is_ho": ho,
        "waiting": ret_svc.rows(db, [r for r in rets if r.status == "pending"], deciding=ho),
        "done": ret_svc.rows(db, [r for r in rets if r.status != "pending"]),
        "reasons": ret_svc.LABEL, "labels": ret_svc.STATUS_LABEL, "outcome_label": ret_svc.OUTCOME_LABEL,
        "can_ask": auth.has_perm(user, "pos"), "page_title": "Material Returns"})


@router.get("/returns/new")
def return_new(request: Request, request_id: int = 0, user=Depends(auth.require_perm("pos")),
               db: Session = Depends(get_main_session)):
    """From a received request, or any item of the shop's stock."""
    req = db.get(StockRequest, request_id) if request_id else None
    if request_id and not req:
        raise HTTPException(404, "request not found")
    if req:
        require_shop(user, req.shop_id)
    ctx = shop_context(request, db, user, "retForm", stock=True)
    stock = stock_by_shop(db, [s.id for s in ctx["shops"]])
    held = {pid for by in stock.values() for pid, q in by.items() if q > 0}
    prods = [] if req else [{"id": p.id, "name": p.name, "sku": p.sku} for p in db.execute(select(Product).where(
        Product.kind != "service").order_by(Product.name)).scalars() if p.id in held]
    recent = []
    if not req:
        stmt = select(StockRequest).where(StockRequest.status == "received").order_by(StockRequest.id.desc()).limit(40)
        if user.shop_id:
            stmt = stmt.where(StockRequest.shop_id == user.shop_id)
        recent = [r for r in db.execute(stmt).scalars() if ret_svc.returnable(db, r)]
    return render(request, "return_new.html", {
        "user": user, **ctx, "req": req, "lines": ret_svc.returnable(db, req) if req else [],
        "prods": prods, "stock": stock, "recent": recent, "reasons": ret_svc.REASONS,
        "page_title": "Give Goods Back"})


@router.post("/returns/new")
async def return_create(request: Request, user=Depends(auth.require_perm("pos")),
                        db: Session = Depends(get_main_session)):
    form = await request.form()
    raw_line, raw_prod = str(form.get("line_id") or ""), str(form.get("product_id") or "")
    try:
        line_id = int(raw_line) if raw_line.isdigit() else None
        if line_id:
            from ..models import StockRequestLine
            line = db.get(StockRequestLine, line_id)
            req = db.get(StockRequest, line.request_id) if line else None
            if not req:
                raise ValueError("those goods are no longer on file")
            require_shop(user, req.shop_id)
            shop_id = req.shop_id
        else:
            shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
        try:
            qty = float(form.get("qty") or 0)
        except ValueError:
            raise ValueError("enter how many are given back")
        ret_svc.create(db, shop_id=shop_id, product_id=int(raw_prod) if raw_prod.isdigit() else 0, qty=qty,
                       reason=str(form.get("reason") or ""), wants=str(form.get("wants") or "replace"),
                       note=form.get("note", ""), user_id=user.id, request_line_id=line_id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    return redirect("/returns")


@router.post("/returns/{rid}/{action}")
async def return_answer(rid: int, action: str, request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    ret = _ret_or_404(db, rid)
    form = await request.form()
    if action == "cancel":
        _guard(user)
        require_shop(user, ret.shop_id)
    elif action in ("accept", "reject"):
        if not req_svc.is_head_office_user(user):
            raise HTTPException(403, "Only the head office answers returns.")
    else:
        raise HTTPException(404)
    try:
        if action == "cancel":
            ret_svc.cancel(db, ret, user.id)
        elif action == "reject":
            ret_svc.reject(db, ret, reply=form.get("reply", ""), user_id=user.id)
        else:
            ret_svc.accept(db, ret, outcome=str(form.get("outcome") or ""), replace=form.get("replace") == "on",
                           reply=form.get("reply", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    return redirect("/returns")
