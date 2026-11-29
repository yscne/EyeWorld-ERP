"""Outbound sync agent for shop nodes.

Pushes captured changesets to HQ and pulls global-data updates. Store-and-
forward: nothing is deleted until HQ acknowledges (idempotent by UUID).
"""
from __future__ import annotations

import httpx
from sqlalchemy import select

from .. import config
from ..db import session_scope
from ..models import ChangeLog
from ..services.sync_capture import get_cursor, mark_pushed


def push_to_hq() -> dict:
    if not config.is_shop():
        return {"ok": False, "detail": "not a shop node"}
    cfg = config.sync_config()
    url = cfg.get("central_url", "").rstrip("/")
    token = cfg.get("token", "")
    if not url or not token:
        return {"ok": False, "detail": "sync not configured"}
    total_pushed = 0
    last_stats: dict = {}
    while True:
        with session_scope() as db:
            last = get_cursor(db, "pushed_seq")
            pulled_seq = get_cursor(db, "hqlast_seq")
            rows = db.execute(
                select(ChangeLog).where(ChangeLog.seq > last).order_by(ChangeLog.seq).limit(500)
            ).scalars().all()
            if not rows:
                break
            changes = [
                {"seq": r.seq, "txn": r.txn, "entity": r.entity, "op": r.op,
                 "row_uuid": r.row_uuid, "payload": r.payload}
                for r in rows
            ]
        try:
            resp = httpx.post(
                f"{url}/sync/push",
                json={"changes": changes, "last_pulled_seq": pulled_seq},
                headers={"X-Shop-Token": token}, timeout=15,
            )
            resp.raise_for_status()
            last_stats = resp.json()
        except Exception as exc:  # network down -> retry next tick
            return {"ok": False, "pushed": total_pushed, "detail": str(exc)}
        with session_scope() as db:
            mark_pushed(db, "pushed_seq", str(rows[-1].seq))
        total_pushed += len(rows)
        if len(rows) < 500:
            break
    return {"ok": True, "pushed": total_pushed, **last_stats}


def pull_from_hq() -> dict:
    if not config.is_shop():
        return {"ok": False, "detail": "not a shop node"}
    cfg = config.sync_config()
    url = cfg.get("central_url", "").rstrip("/")
    token = cfg.get("token", "")
    if not url or not token:
        return {"ok": False, "detail": "sync not configured"}
    total_pulled = 0
    last_stats: dict = {}
    while True:
        with session_scope() as db:
            last = get_cursor(db, "hqlast_seq")
        try:
            resp = httpx.post(
                f"{url}/sync/pull", json={"since": last},
                headers={"X-Shop-Token": token}, timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            return {"ok": False, "pulled": total_pulled, "detail": str(exc)}
        changes = data.get("changes", [])
        latest = data.get("latest", last)
        if changes:
            from ..services import merge
            with session_scope() as db:
                last_stats = merge.apply_changeset(db, "hq", changes, direction="down")
                mark_pushed(db, "hqlast_seq", str(latest))
            total_pulled += len(changes)
        else:
            with session_scope() as db:
                mark_pushed(db, "hqlast_seq", str(latest))
            break
        if len(changes) < 1000:
            break
    return {"ok": True, "pulled": total_pulled, **last_stats}
