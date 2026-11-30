"""Sync API endpoints (mounted on both node types).

POST /sync/push  — shop pushes its change-log rows to HQ (token auth)
POST /sync/pull  — shop pulls HQ-authored global-data changes
POST /sync/register — HQ registers a shop and issues its token
"""
from __future__ import annotations

import uuid as _uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_main_session
from ..models import ChangeLog, Shop, SyncState
from ..services import merge
from ..services.sync_capture import mark_pushed

router = APIRouter(prefix="/sync", tags=["sync"])


async def _json_body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


def _shop_from_token(db: Session, token: str) -> Shop:
    if not token:
        raise HTTPException(status_code=401, detail="invalid shop token")
    shop = db.execute(select(Shop).where(Shop.token == token)).scalar_one_or_none()
    if not shop or not shop.active:
        raise HTTPException(status_code=401, detail="invalid shop token")
    return shop


@router.post("/push")
async def push(
    request: Request,
    db: Session = Depends(get_main_session),
    x_shop_token: str = Header(default=""),
):
    if config.mode() != "hq":
        raise HTTPException(status_code=400, detail="only HQ accepts pushes")
    shop = _shop_from_token(db, x_shop_token)
    payload = await _json_body(request)
    changes = payload.get("changes", [])
    stats = merge.apply_changeset(db, shop.code, changes, direction="up")
    pulled_to = payload.get("last_pulled_seq")
    if pulled_to is not None:
        mark_pushed(db, f"pulled_seq:{shop.code}", str(pulled_to))
    return {"ok": True, "shop": shop.code, **stats}


@router.post("/pull")
async def pull(
    request: Request,
    db: Session = Depends(get_main_session),
    x_shop_token: str = Header(default=""),
):
    body = await _json_body(request)
    since_seq = int(body.get("since", 0))
    if config.mode() == "hq":
        _shop_from_token(db, x_shop_token)
        stmt = (
            select(ChangeLog)
            .where(ChangeLog.seq > since_seq,
                   ChangeLog.entity.in_(merge.HQ_OWNED | {"assets", "staff"}))
            .order_by(ChangeLog.seq).limit(1000)
        )
        rows = db.execute(stmt).scalars().all()
        return {
            "changes": [
                {"seq": r.seq, "txn": r.txn, "entity": r.entity, "op": r.op,
                 "row_uuid": r.row_uuid, "payload": r.payload}
                for r in rows
            ],
            "latest": max((r.seq for r in rows), default=since_seq),
        }
    latest = db.execute(select(ChangeLog.seq).order_by(ChangeLog.seq.desc()).limit(1)).scalar() or 0
    return {"latest": latest, "changes": []}


@router.post("/register")
async def register(
    request: Request,
    user=Depends(auth.require_user),
    db: Session = Depends(get_main_session),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    if config.mode() != "hq":
        raise HTTPException(status_code=400, detail="HQ only")
    payload = await _json_body(request)
    code = (payload.get("code") or "").upper()
    if not code:
        raise HTTPException(status_code=400, detail="code required")
    existing = db.execute(select(Shop).where(Shop.code == code)).scalar_one_or_none()
    if existing:
        return {"code": existing.code, "existing": True}
    shop = Shop(code=code, name=payload.get("name", code))
    shop.token = _uuid.uuid4().hex
    db.add(shop)
    db.commit()
    return {"code": shop.code, "token": shop.token, "existing": False}
