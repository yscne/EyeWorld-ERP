"""A shop computer's link to the main computer.

Every few seconds (and straight after this computer saves something) it sends
its own changes up and takes back everything the main computer has from the
other computers. If the network is down it simply tries again later: nothing
is lost, because a change leaves the outbox only once the main computer has
confirmed it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading

import httpx
from sqlalchemy import func, select

from .. import config
from ..db import session_scope
from ..models import ChangeLog
from . import node, replicate
from .sync_capture import get_cursor, mark_pushed

log = logging.getLogger("optiflow.sync")
_wake = threading.Event()
_run_lock = threading.Lock()
BATCH = 400


def _conf() -> tuple[str, str]:
    sc = config.sync_config()
    return str(sc.get("central_url") or "").rstrip("/"), str(sc.get("token") or "")


def waiting(db) -> int:
    """This computer's changes the main computer has not confirmed yet."""
    last = get_cursor(db, "pushed_seq")
    return db.execute(select(func.count(ChangeLog.seq)).where(
        ChangeLog.seq > last, ChangeLog.branch_id == node.shop_code())).scalar() or 0


def push_to_hq() -> dict:
    if not node.is_shop():
        return {"ok": False, "detail": "not a shop computer"}
    url, token = _conf()
    if not url or not token:
        return {"ok": False, "detail": "not connected to a main computer yet"}
    sent = 0
    while True:
        with session_scope() as db:
            last = get_cursor(db, "pushed_seq")
            rows = db.execute(select(ChangeLog).where(ChangeLog.seq > last, ChangeLog.branch_id == node.shop_code())
                              .order_by(ChangeLog.seq).limit(BATCH)).scalars().all()
            left = waiting(db)
            if not rows:
                return {"ok": True, "pushed": sent, "waiting": 0}
            changes = [{"seq": r.seq, "txn": r.txn, "entity": r.entity, "op": r.op,
                        "row_uuid": r.row_uuid, "payload": r.payload} for r in rows]
        r = httpx.post(f"{url}/sync/push", json={"changes": changes, "waiting": left},
                       headers={"X-Shop-Token": token}, timeout=30)
        r.raise_for_status()
        with session_scope() as db:
            mark_pushed(db, "pushed_seq", str(rows[-1].seq))
        sent += len(rows)


def pull_from_hq() -> dict:
    if not node.is_shop():
        return {"ok": False, "detail": "not a shop computer"}
    url, token = _conf()
    if not url or not token:
        return {"ok": False, "detail": "not connected to a main computer yet"}
    got = 0
    while True:
        with session_scope() as db:
            since = get_cursor(db, "hqlast_seq")
        r = httpx.post(f"{url}/sync/pull", json={"since": since, "settings": config.load_config().get("_main_settings_hash", "")},
                       headers={"X-Shop-Token": token}, timeout=60)
        r.raise_for_status()
        data = r.json()
        if data.get("settings"):
            _take_settings(data["settings"], data.get("settings_hash", ""))
        changes = data.get("changes") or []
        with session_scope() as db:
            if changes:
                replicate.apply(db, changes, origin="HQ")
            mark_pushed(db, "hqlast_seq", str(data.get("latest", since)))
        got += len(changes)
        if not data.get("more"):
            return {"ok": True, "pulled": got}


# settings the main computer decides for everyone (company details, print layouts...)
LOCAL_KEYS = {"mode", "sync", "security", "seed_user", "backup", "server", "node", "_main_settings_hash"}


def main_settings(cfg: dict) -> tuple[dict, str]:
    keep = {k: v for k, v in cfg.items() if k not in LOCAL_KEYS}
    h = hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()
    return keep, h


def _take_settings(settings: dict, h: str) -> None:
    from . import company
    try:
        company.write_config({**settings, "_main_settings_hash": h})
        config.load_config(force=True)
    except Exception:
        log.exception("could not save the main computer's settings")


def sync_now() -> dict:
    """Push then pull, once. Safe to call from any thread."""
    if not node.paired():
        return {"ok": False, "detail": "not connected to a main computer yet"}
    with _run_lock:
        try:
            up = push_to_hq()
            down = pull_from_hq()
            with session_scope() as db:
                left = waiting(db)
            node.note_ok(left)
            return {"ok": True, **up, **down, "waiting": left}
        except Exception as e:
            try:
                with session_scope() as db:
                    left = waiting(db)
            except Exception:
                left = None
            node.note_fail(_plain(e), left)
            return {"ok": False, "detail": _plain(e)}


def _plain(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        if e.response.status_code == 401:
            return "the main computer does not recognise this shop computer (pair it again)"
        return f"the main computer answered {e.response.status_code}"
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "cannot reach the main computer"
    if isinstance(e, httpx.TimeoutException):
        return "the main computer is not answering"
    return str(e)[:160] or type(e).__name__


def wake() -> None:
    """Something was saved: sync soon instead of waiting for the next tick."""
    _wake.set()


def start_loop() -> None:
    sc = config.sync_config()
    interval = int(sc.get("interval_sec") or 15) if node.paired() else 0
    if interval <= 0:
        return

    def run():
        _wake.wait(3)
        while True:
            _wake.clear()
            try:
                sync_now()
            except Exception:
                log.exception("sync tick failed")
            _wake.wait(interval if node.online() else min(interval, 10))

    threading.Thread(target=run, name="optiflow-sync", daemon=True).start()
