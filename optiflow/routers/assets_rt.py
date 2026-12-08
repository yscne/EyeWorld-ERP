"""Assets: types, auto-tagged register, dual-method depreciation,
maintenance log, NBV reporting."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Asset, AssetMaintenance, AssetType, Shop
from ..services import accounting
from ..services.sync_capture import capture, txn
from ..web import (bind, redirect, render, parse_date, posted_shop_id,
                   require_shop, shop_context)

router = APIRouter()


@router.get("/asset-types")
def asset_types(request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    rows = db.execute(select(AssetType).order_by(AssetType.name)).scalars().all()
    usage = {t: c for t, c in db.execute(
        select(AssetType.name, func.count())
        .join(Asset, Asset.asset_type_id == AssetType.id)
        .group_by(AssetType.name)).all()}
    return render(request, "asset_types.html", {
        "user": user, "rows": rows, "usage": usage,
        "page_title": "Asset Types"})


@router.post("/asset-types")
async def asset_type_create(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "name required")
    at = AssetType(name=name,
                   life_months=int(form.get("life_months", 60) or 60),
                   method=str(form.get("method", "straight_line")))
    db.add(at)
    db.flush()
    capture(db, at)
    db.commit()
    return redirect("/asset-types")


@router.get("/assets")
def assets(request: Request, user=Depends(auth.require_user),
           db: Session = Depends(get_main_session)):
    rows = db.execute(select(Asset).order_by(Asset.id.desc())).scalars().all()
    types = {t.id: t for t in db.execute(select(AssetType)).scalars().all()}
    maint_counts: dict[int, int] = {}
    for aid, c in db.execute(select(AssetMaintenance.asset_id, func.count())
                             .group_by(AssetMaintenance.asset_id)).all():
        maint_counts[aid] = c
    monthly = sum(_monthly_dep(a, types.get(a.asset_type_id)) for a in rows
                  if a.status == "active")
    nbv_total = sum(a.cost - a.accumulated for a in rows if a.status == "active")
    return render(request, "assets.html", {
        "user": user, "rows": rows, "types": types, **shop_context(request, db, user),
        "maint_counts": maint_counts, "monthly_dep": round(monthly, 2),
        "nbv_total": round(nbv_total, 2),
        "page_title": "Asset Register"})


def _monthly_dep(a: Asset, atype: AssetType | None = None) -> float:
    method = a.method or (atype.method if atype else "straight_line")
    life = a.life_months or (atype.life_months if atype else 60)
    if life <= 0:
        return 0.0
    if method == "reducing_balance":
        rate = 1.0 - (a.salvage / a.cost) ** (1.0 / life) if a.cost > 0 and a.salvage > 0 else 2.0 / life
        return max(0.0, (a.cost - a.accumulated) * rate)
    return max(0.0, (a.cost - a.salvage) / life)


def _next_tag(db: Session, shop_id: int | None) -> str:
    shop = db.get(Shop, shop_id or 1)
    code = shop.code if shop else "HQ"
    prefix = f"AST-{code}-"
    last = db.execute(select(Asset.tag).where(Asset.tag.like(prefix + "%"))
                      .order_by(Asset.tag.desc()).limit(1)).scalar()
    n = 1
    if last:
        try:
            n = int(last.rsplit("-", 1)[-1]) + 1
        except ValueError:
            pass
    return f"{prefix}{n:04d}"


@router.post("/assets")
async def asset_create(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    form = await request.form()
    atype = db.get(AssetType, int(form.get("asset_type_id") or 0) or None)
    cost = float(form.get("cost", 0) or 0)
    if cost <= 0:
        raise HTTPException(400, "cost required")
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    tag = str(form.get("tag", "") or "").strip() or _next_tag(db, shop_id)
    asset = Asset(
        tag=tag,
        name=str(form.get("name", "") or "").strip() or f"{atype.name if atype else 'Asset'} {tag}",
        category=atype.name if atype else str(form.get("category", "equipment")),
        asset_type_id=atype.id if atype else None,
        shop_id=shop_id,
        acquired_on=parse_date(form.get("acquired_on"), datetime.utcnow()),
        cost=cost, salvage=float(form.get("salvage", 0) or 0),
        life_months=int(form.get("life_months") or (atype.life_months if atype else 60)),
        method=str(form.get("method") or (atype.method if atype else "straight_line")),
        assigned_to=str(form.get("assigned_to", "") or ""),
    )
    db.add(asset)
    db.flush()
    capture(db, asset)
    accounting.post(db, f"Asset purchase {asset.tag}",
                    [("1500", asset.cost, 0), ("1110", 0, asset.cost)],
                    source="asset", ref_type="asset", ref_id=asset.id,
                    ref_uuid=asset.uuid, shop_id=shop_id, user_id=user.id)
    db.commit()
    return redirect("/assets")


@router.post("/assets/{aid}/maintain")
async def asset_maintain(aid: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    form = await request.form()
    a = db.get(Asset, aid)
    if not a:
        raise HTTPException(404)
    require_shop(user, a.shop_id)
    cost = float(form.get("cost", 0) or 0)
    m = AssetMaintenance(asset_id=a.id,
                         performed_on=parse_date(form.get("performed_on"), datetime.utcnow()),
                         description=str(form.get("description", "") or ""),
                         cost=cost, vendor=str(form.get("vendor", "") or ""))
    db.add(m)
    db.flush()
    capture(db, m)
    if cost > 0:
        accounting.post(db, f"Asset maintenance {a.tag}: {m.description[:60]}",
                        [("6650", cost, 0), ("1100", 0, cost)],
                        source="asset_maintenance", ref_type="asset_maintenance",
                        ref_id=m.id, ref_uuid=m.uuid, shop_id=a.shop_id or None, user_id=user.id)
    db.commit()
    return redirect("/assets")


@router.post("/assets/depreciate")
async def depreciate(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    """All shops in one entry; a user tied to one shop depreciates that shop's assets only."""
    form = await request.form()
    months = int(form.get("months", 1) or 1)
    total = 0.0
    stmt = select(Asset).where(Asset.status == "active")
    if user.shop_id:
        stmt = stmt.where(Asset.shop_id == user.shop_id)
    with txn() as t:
        for a in db.execute(stmt).scalars():
            atype = db.get(AssetType, a.asset_type_id) if a.asset_type_id else None
            remaining = a.cost - a.salvage - a.accumulated
            dep = 0.0
            for _ in range(months):
                m = _monthly_dep(a, atype)
                m = min(m, max(0.0, (a.cost - a.salvage) - a.accumulated))
                if m <= 0:
                    break
                a.accumulated = round(a.accumulated + m, 2)
                dep += m
            dep = min(round(dep, 2), max(remaining, 0.0))
            if dep > 0:
                total += dep
                capture(db, a, "update", t)
        if total > 0:
            accounting.post(db, f"Depreciation run ({months}m)",
                            [("6300", round(total, 2), 0), ("1511", 0, round(total, 2))],
                            source="depreciation", shop_id=user.shop_id, user_id=user.id)
    db.commit()
    return redirect("/assets")


@router.post("/assets/{aid}/dispose")
async def dispose(aid: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    form = await request.form()
    a = db.get(Asset, aid)
    if not a:
        raise HTTPException(404)
    require_shop(user, a.shop_id)
    if a.status == "disposed":
        raise HTTPException(400, "asset already disposed")
    value = float(form.get("value", 0) or 0)
    with txn() as t:
        a.status = "disposed"
        a.disposed_on = datetime.utcnow()
        a.disposed_value = value
        nbv = round(a.cost - a.accumulated, 2)
        lines = [("1110", value, 0), ("1511", a.accumulated, 0), ("1500", 0, a.cost)]
        loss = round(nbv - value, 2)
        if loss > 0.009:
            lines.append(("6700", loss, 0))
        elif loss < -0.009:
            lines.append(("4200", 0, -loss))
        accounting.post(db, f"Asset disposal {a.tag}", lines, source="asset",
                        ref_type="asset", ref_id=a.id, ref_uuid=a.uuid,
                        shop_id=a.shop_id, user_id=user.id)
        capture(db, a, "update", t)
    db.commit()
    return redirect("/assets")


def _synthetic(name: str, amount: float):
    from ..models import SyncState
    obj = SyncState(key=f"depr_{datetime.utcnow().timestamp()}", value=str(amount))
    obj.uuid = f"depr-{datetime.utcnow().timestamp()}"
    return obj
