"""How shop computers talk to the main computer.

POST /sync/push      a shop computer sends its own changes (shop key)
POST /sync/pull      a shop computer takes everything else, in order (shop key)
POST /sync/pair      a new shop computer swaps a pairing code for its shop key
GET  /sync/snapshot  a new shop computer downloads its starting copy (shop key)
POST /sync/register  admin: add a shop and give it a key
"""
from __future__ import annotations

import json
import os
import secrets
import uuid as _uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .. import auth, config
from ..db import get_main_session
from ..models import ChangeLog, Shop, SyncState
from ..services import node, replicate
from ..services.sync_capture import mark_pushed

router = APIRouter(prefix="/sync", tags=["sync"])
PAGE = 1000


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


def _main_only() -> None:
    if config.mode() != "hq":
        raise HTTPException(status_code=400, detail="only the main computer does this")


@router.post("/push")
async def push(request: Request, db: Session = Depends(get_main_session), x_shop_token: str = Header(default="")):
    _main_only()
    shop = _shop_from_token(db, x_shop_token)
    body = await _json_body(request)
    changes = body.get("changes") or []
    # a batch that arrives twice (the answer got lost) is applied once
    done = int((db.get(SyncState, f"applied_seq:{shop.code}") or SyncState(value="0")).value or 0)
    fresh = [c for c in changes if int(c.get("seq") or 0) > done]
    stats = replicate.apply(db, fresh, origin=shop.code) if fresh else {"applied": 0, "skipped": 0, "rejected": 0}
    if changes:
        mark_pushed(db, f"applied_seq:{shop.code}", str(max(int(c.get("seq") or 0) for c in changes)))
    node.note_seen(shop.code, int(body.get("waiting") or 0))
    return {"ok": True, "shop": shop.code, **stats}


def _clean(row: ChangeLog) -> str:
    """No shop computer gets another shop's sync key."""
    if row.entity != "shops":
        return row.payload
    p = json.loads(row.payload)
    p.pop("token", None)
    if "_changed" in p:
        p["_changed"] = [c for c in p["_changed"] if c != "token"]
    return json.dumps(p)


@router.post("/pull")
async def pull(request: Request, db: Session = Depends(get_main_session), x_shop_token: str = Header(default="")):
    body = await _json_body(request)
    since = int(body.get("since", 0) or 0)
    if config.mode() != "hq":
        return {"latest": since, "changes": []}
    shop = _shop_from_token(db, x_shop_token)
    mark_pushed(db, f"pulled_seq:{shop.code}", str(since))     # it has everything up to here
    rows = db.execute(select(ChangeLog).where(ChangeLog.seq > since).order_by(ChangeLog.seq)
                      .limit(PAGE + 1)).scalars().all()
    more = len(rows) > PAGE
    rows = rows[:PAGE]
    latest = rows[-1].seq if rows else since
    out = [{"seq": r.seq, "txn": r.txn, "entity": r.entity, "op": r.op, "row_uuid": r.row_uuid, "payload": _clean(r)}
           for r in rows if r.branch_id != shop.code and r.entity not in replicate.LOCAL_ONLY]
    from ..services.sync_client import main_settings
    settings, h = main_settings(config.load_config())
    node.note_seen(shop.code, node.seen().get(shop.code, {}).get("waiting", 0))
    return {"latest": latest, "more": more, "changes": out,
            **({"settings": settings, "settings_hash": h} if body.get("settings") != h else {})}


# -------------------------------------------------------------- pairing
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_pair_code(db: Session, shop: Shop) -> str:
    """A one-day code a new computer for this shop types in to join."""
    code = "".join(secrets.choice(ALPHABET) for _ in range(8))
    if not shop.token:
        shop.token = _uuid.uuid4().hex
    db.add(SyncState(key=f"pair:{code}", value=f"{shop.id}|{(datetime.utcnow() + timedelta(days=1)).isoformat()}"))
    return code


@router.post("/pair")
async def pair(request: Request, db: Session = Depends(get_main_session)):
    """A new shop computer swaps its pairing code for the shop's sync key."""
    _main_only()
    from ..security import client_ip, login_limiter
    gate = f"pair:{client_ip(request)}"
    if login_limiter.locked(gate):
        raise HTTPException(429, "Too many wrong codes. Wait a few minutes and try again.")
    body = await _json_body(request)
    code = "".join(ch for ch in str(body.get("code") or "").upper() if ch.isalnum())
    row = db.get(SyncState, f"pair:{code}") if code else None
    shop = None
    if row:
        sid, _, until = row.value.partition("|")
        if datetime.fromisoformat(until) > datetime.utcnow():
            shop = db.get(Shop, int(sid))
    if not shop or not shop.active:
        login_limiter.fail(gate)
        raise HTTPException(403, "That pairing code is wrong or has run out. Make a new one on the main computer.")
    login_limiter.reset(gate)
    db.delete(row)
    # the new computer numbers its changes from 1: forget how far the one before it got,
    # or its first changes would be taken for ones already applied
    done = db.get(SyncState, f"applied_seq:{shop.code}")
    if done is not None:
        db.delete(done)
    shop.own_computer = True
    # every shop's order numbers start with its own letters, fixed before any copy is made
    from ..services import numbering
    for s in db.execute(select(Shop)).scalars():
        numbering.shop_prefix(db, s.id)
    db.commit()
    return {"ok": True, "shop_code": shop.code, "shop_name": shop.name, "node": shop.id, "token": shop.token}


@router.get("/snapshot")
def snapshot(db: Session = Depends(get_main_session), x_shop_token: str = Header(default="")):
    """The whole database as it is now, for a new shop computer to start from."""
    _main_only()
    _shop_from_token(db, x_shop_token)
    db.commit()
    path, seq = replicate.snapshot(str(db.get_bind().url.database))
    return FileResponse(path, media_type="application/octet-stream", filename="start.db",
                        headers={"X-Main-Seq": str(seq)}, background=BackgroundTask(os.remove, path))


@router.post("/register")
async def register(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    _main_only()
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
