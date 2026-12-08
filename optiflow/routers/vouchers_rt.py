"""Voucher register, entry and detail (receipts / payments / contra)."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Customer, Shop, Supplier, Voucher
from ..web import render, redirect, posted_shop_id, shop_context
from ..services import vouchers as vsvc

router = APIRouter()


@router.get("/vouchers")
def vouchers_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    kind = request.query_params.get("kind", "")
    q = select(Voucher).order_by(Voucher.id.desc()).limit(300)
    if kind in ("receipt", "payment", "contra"):
        q = q.where(Voucher.kind == kind)
    rows = db.execute(q).scalars().all()
    return render(request, "vouchers.html", {
        "user": user, "rows": rows, "f_kind": kind,
        "all_shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
        "page_title": "Vouchers"})


@router.get("/vouchers/new")
def voucher_new(request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    accs = vsvc.counter_accounts(db)
    customers = db.execute(select(Customer).where(Customer.active == True)  # noqa: E712
                           .order_by(Customer.name)).scalars().all()
    suppliers = db.execute(select(Supplier).order_by(Supplier.name)
                           .limit(200)).scalars().all()
    return render(request, "voucher_new.html", {
        "user": user, "accounts": accs, "customers": customers,
        "suppliers": suppliers, "page_title": "New Voucher",
        **shop_context(request, db, user, "voucherForm")})


@router.post("/vouchers/new")
async def voucher_create(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    form = await request.form()
    import json as _json
    try:
        counter = _json.loads(form.get("counter", "[]"))
    except ValueError:
        raise HTTPException(400, "invalid counter lines")
    party_id = form.get("party_id")
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    try:
        v = vsvc.create_voucher(
            db, shop_id=shop_id,
            kind=form.get("kind", "receipt"), mode=form.get("mode", "cash"),
            amount=float(form.get("amount", 0)), counter_lines=counter,
            user_id=user.id, party_type=form.get("party_type", ""),
            party_id=int(party_id) if party_id else None,
            to_mode=form.get("to_mode") or None,
            note=form.get("note", ""))
        db.commit()
    except ValueError as e:
        raise HTTPException(400, str(e))
    return redirect(f"/vouchers/{v.id}")


@router.get("/vouchers/{voucher_id}")
def voucher_view(voucher_id: int, request: Request,
                 user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    if not (auth.has_perm(user, "accounting")):
        raise HTTPException(403)
    v = db.get(Voucher, voucher_id)
    if not v:
        raise HTTPException(404)
    lines = vsvc.voucher_lines(db, v)
    return render(request, "voucher_view.html", {
        "user": user, "v": v, "lines": lines, "shop": db.get(Shop, v.shop_id),
        "party": vsvc.party_name(db, v), "ref": vsvc.linked_ref(db, v),
        "page_title": v.number})

