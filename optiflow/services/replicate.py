"""Keeping every computer's copy of the data the same.

How it works:

* Record ids never clash. The main computer hands out ids below 1,000,000,000;
  the computer of the shop with id N hands out ids from N x 1,000,000,000. A
  row therefore has the same id on every computer and links between rows
  (an order line's order_id) mean the same everywhere.
* Every insert, change and delete is written to the change log automatically,
  in the same database transaction, whatever code made it.
* A shop computer sends its own changes to the main computer and takes back
  everything else, in the order the main computer saw it. The main computer
  applies a shop's changes and passes them on to the other shops.
* A change carries only the fields it changed, so two shops editing different
  fields of the same customer both keep their edit. Loyalty points are added
  up rather than overwritten.
* Products, prices, users, suppliers, shops and ledger accounts belong to the
  main computer: a shop computer cannot change them.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time

from sqlalchemy import event, insert, inspect, select, text
from sqlalchemy.orm import Session

from ..models import Base, ChangeLog
from . import node

SPAN = 1_000_000_000

# never leave the computer they were made on
LOCAL_ONLY = {"change_log", "sync_state", "merge_log", "user_sessions", "sync_id_map", "field_versions",
              "app_sessions", "product_photos"}
# only the main computer may change these
MAIN_OWNED = {"products", "brands", "categories", "accounts", "shops", "users", "suppliers", "tax_rates"}
# columns a shop computer may still change locally (sign-in housekeeping); not sent
LOCAL_OK = {"shops": {"order_prefix"}}
# counters: a change is added to the other computer's value, not written over it
COUNTERS = {"customers": {"loyalty_points"}}

_APPLYING: ContextVar[str] = ContextVar("optiflow_applying", default="")
_APPLY_AT: ContextVar[str] = ContextVar("optiflow_apply_at", default="")
_LOCAL: ContextVar[bool] = ContextVar("optiflow_local_upkeep", default=False)
_ALLOC = threading.Lock()
_LAST: dict[tuple[str, str, int], int] = {}
_installed = False


def id_range() -> tuple[int, int]:
    n = node.node_number()
    return n * SPAN, (n + 1) * SPAN


@contextmanager
def applying(origin: str):
    """Changes made inside come from another computer (origin = its shop code)."""
    tok = _APPLYING.set(origin or "HQ")
    try:
        yield
    finally:
        _APPLYING.reset(tok)


@contextmanager
def local_upkeep():
    """Startup housekeeping on a shop computer: allowed, and not sent anywhere."""
    tok = _LOCAL.set(True)
    try:
        yield
    finally:
        _LOCAL.reset(tok)


# ------------------------------------------------------------ the listeners
def _pk_table(obj):
    mapper = inspect(obj).mapper
    pk = mapper.primary_key
    if len(pk) != 1 or pk[0].name != "id":
        return None
    return pk[0].table.name


def _changed(obj) -> dict:
    """Changed column name -> previous value (None when not known)."""
    st = inspect(obj)
    out = {}
    for attr in st.mapper.column_attrs:
        h = st.attrs[attr.key].history
        if h.has_changes():
            out[attr.columns[0].name] = h.deleted[0] if h.deleted else None
    return out


def _one_off(data):
    # A branch can insert a new, inactive stock identity for a special order.
    # It cannot publish a catalogue item, barcode or change any existing row.
    key = data.get("uuid")
    return (isinstance(key, str) and len(key) == 32 and data.get("sku") == "SO-" + key
            and data.get("active") is False and not data.get("barcode") and not data.get("item_no")
            and not data.get("cost") and not data.get("min_level"))


def _before_flush(session: Session, _ctx, _instances) -> None:
    origin = _APPLYING.get()
    shop = node.is_shop()
    # a shop computer may not change what the main computer owns
    if shop and not origin and not _LOCAL.get():
        for obj in list(session.new) + list(session.deleted):
            t = getattr(obj, "__tablename__", "")
            if t == "products" and obj in session.new and _one_off(_snapshot(obj)):
                continue
            if t in MAIN_OWNED:
                raise node.MainOnly(t)
        for obj in session.dirty:
            t = getattr(obj, "__tablename__", "")
            if t in MAIN_OWNED and set(_changed(obj)) - LOCAL_OK.get(t, set()):
                raise node.MainOnly(t)
    # ids from this computer's own block
    want: dict[str, list] = {}
    for obj in session.new:
        t = _pk_table(obj)
        if t and t not in LOCAL_ONLY and getattr(obj, "id", None) is None:
            want.setdefault(t, []).append(obj)
    if not want:
        return
    lo, hi = id_range()
    conn = session.connection()
    key0 = str(conn.engine.url)
    with _ALLOC:
        for t, objs in want.items():
            if not shop:
                # the main computer's ids are the low ones; SQLite's own next id
                # (highest + 1) is right until a shop's rows are in the table
                if conn.execute(text(f'SELECT 1 FROM "{t}" WHERE id >= :hi LIMIT 1'), {"hi": hi}).first() is None:
                    continue
            top = conn.execute(text(f'SELECT max(id) FROM "{t}" WHERE id >= :lo AND id < :hi'),
                               {"lo": lo, "hi": hi}).scalar() or lo
            last = _LAST.get((key0, t, lo), 0)
            nxt = max(int(top), last if lo <= last < hi else 0)
            for obj in objs:
                nxt += 1
                obj.id = nxt
            _LAST[(key0, t, lo)] = nxt


def _value(v):
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, bytes):
        return None
    return v


def _snapshot(obj) -> dict:
    return {c.name: _value(getattr(obj, attr.key))
            for attr in inspect(obj).mapper.column_attrs for c in attr.columns[:1]}


def _after_flush(session: Session, _ctx) -> None:
    origin = _APPLYING.get()
    shop = node.is_shop()
    if _LOCAL.get():
        return
    relay = not (shop and origin)       # a shop computer passes nothing on
    from ..services.sync_capture import _ACTOR, _current_txn
    uid, uname = _ACTOR.get()
    branch = origin or node.shop_code()
    txn = _current_txn()
    now = datetime.utcnow()
    stamp = _APPLY_AT.get() or f"{now.isoformat()}|{branch}"
    rows = []
    versions = []

    def add(obj, op: str, changed: dict | None = None):
        t = getattr(obj, "__tablename__", "")
        if not t or t in LOCAL_ONLY:
            return
        payload = _snapshot(obj)
        if shop and t in MAIN_OWNED and not (t == "products" and op == "insert" and _one_off(payload)):
            return
        if changed is not None:
            payload["_changed"] = sorted(changed)
            payload["_at"] = stamp
            versions.extend({"e": t, "r": payload.get("id"), "f": f, "ts": stamp}
                            for f in changed if f not in COUNTERS.get(t, ()) and payload.get("id") is not None)
            olds = {k: _value(v) for k, v in changed.items() if k in COUNTERS.get(t, ())}
            if olds:
                payload["_was"] = olds
        rows.append({"branch_id": branch, "txn": txn[:40], "entity": t, "op": op,
                     "row_uuid": str(getattr(obj, "uuid", "") or "")[:32], "user_id": uid,
                     "username": uname or "", "payload": json.dumps(payload, default=str), "created_at": now})

    for obj in session.new:
        add(obj, "insert")
    for obj in session.dirty:
        ch = _changed(obj)
        if ch:
            add(obj, "update", ch)
    for obj in session.deleted:
        add(obj, "delete")
    if versions:
        session.connection().execute(text(
            "INSERT INTO field_versions(entity, row_id, field, ts) VALUES (:e, :r, :f, :ts) "
            "ON CONFLICT(entity, row_id, field) DO UPDATE SET ts = excluded.ts WHERE excluded.ts > field_versions.ts"),
            versions)
    if rows and relay:
        session.connection().execute(insert(ChangeLog.__table__), rows)
        if shop:
            session.info["optiflow_wake"] = True


def _after_commit(session: Session) -> None:
    if session.info.pop("optiflow_wake", False):
        from . import sync_client
        sync_client.wake()


def install() -> None:
    """Hook the listeners into every database session (once)."""
    global _installed
    if _installed:
        return
    event.listen(Session, "before_flush", _before_flush)
    event.listen(Session, "after_flush", _after_flush)
    event.listen(Session, "after_commit", _after_commit)
    _installed = True


# ------------------------------------------------------- applying changes
MODELS: dict[str, type] = {}


def _models() -> dict[str, type]:
    if not MODELS:
        for m in Base.registry.mappers:
            cls = m.class_
            MODELS[cls.__tablename__] = cls
    return MODELS


def _coerce(cls, payload: dict) -> dict:
    out = {}
    for attr in inspect(cls).column_attrs:
        col = attr.columns[0]
        if col.name not in payload:
            continue
        v = payload[col.name]
        if v is not None:
            try:
                pt = col.type.python_type
            except NotImplementedError:
                pt = None
            try:
                if pt is datetime:
                    v = datetime.fromisoformat(str(v))
                elif pt is date:
                    v = date.fromisoformat(str(v)[:10])
                elif pt is time:
                    v = time.fromisoformat(str(v))
                elif pt is bool:
                    v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "t", "yes")
                elif pt is int and not isinstance(v, bool):
                    v = int(float(v))
                elif pt is float:
                    v = float(v)
            except (TypeError, ValueError):
                pass
        out[attr.key] = v
    return out


def apply(db: Session, changes: list[dict], origin: str) -> dict:
    """Apply another computer's changes in order. Returns counts; problems go to
    the merge log so the Sync page can show them."""
    from ..models import MergeLog
    stats = {"applied": 0, "skipped": 0, "rejected": 0}
    models = _models()
    on_main = not node.is_shop()
    with applying(origin):
        for ch in changes:
            ent, op = ch.get("entity", ""), ch.get("op", "")
            cls = models.get(ent)
            if cls is None or ent in LOCAL_ONLY:
                stats["skipped"] += 1
                continue
            payload = ch.get("payload") or {}
            if isinstance(payload, str):
                payload = json.loads(payload)
            rid = payload.get("id")
            new_special = (ent == "products" and op == "insert" and _one_off(payload)
                           and isinstance(rid, int) and rid >= SPAN)
            if on_main and ent in MAIN_OWNED and not new_special:
                stats["rejected"] += 1
                db.add(MergeLog(shop_code=origin, txn=str(ch.get("txn", ""))[:40], entity=ent,
                                row_uuid=str(ch.get("row_uuid", ""))[:32], op=op, status="rejected",
                                detail="only the main computer changes this"))
                continue
            at_tok = _APPLY_AT.set(str(payload.get("_at") or ""))
            try:
                with db.begin_nested():
                    row = db.get(cls, rid) if rid is not None else None
                    if on_main and new_special and row is not None:
                        if row.uuid != payload["uuid"]:
                            raise ValueError("Special order product id already used")
                        # A replay must leave HQ's received cost and barcode intact.
                    elif op == "delete":
                        if row is not None:
                            db.delete(row)
                    elif row is None:
                        data = _coerce(cls, {k: v for k, v in payload.items() if not k.startswith("_")})
                        db.add(cls(**data))
                    else:
                        cols = payload.get("_changed") if op == "update" else None
                        at = payload.get("_at") or ""
                        if cols is not None and at:
                            # a field changed later on some computer keeps that later value
                            have = dict(db.execute(text(
                                "SELECT field, ts FROM field_versions WHERE entity = :e AND row_id = :r"),
                                {"e": ent, "r": rid}).all())
                            cols = [c for c in cols if c in COUNTERS.get(ent, ()) or have.get(c, "") < at]
                        data = _coerce(cls, {k: v for k, v in payload.items()
                                             if not k.startswith("_") and k != "id" and (cols is None or k in cols)})
                        was = payload.get("_was") or {}
                        names = {a.columns[0].name: a.key for a in inspect(cls).column_attrs}
                        for colname in COUNTERS.get(ent, ()):
                            key = names.get(colname)
                            if key in data and colname in was:
                                delta = (data[key] or 0) - (was[colname] or 0)
                                data[key] = (getattr(row, key) or 0) + delta
                        for k, v in data.items():
                            setattr(row, k, v)
                    db.flush()
                stats["applied"] += 1
                _APPLY_AT.reset(at_tok)
                at_tok = None
            except Exception as e:      # one bad row must not stop the rest
                _APPLY_AT.reset(at_tok)
                at_tok = None
                stats["rejected"] += 1
                db.add(MergeLog(shop_code=origin, txn=str(ch.get("txn", ""))[:40], entity=ent,
                                row_uuid=str(ch.get("row_uuid", ""))[:32], op=op, status="rejected",
                                detail=f"{type(e).__name__}: {e}"[:200]))
        db.flush()
    return stats


# ------------------------------------------------------------- snapshots
SYNC_KEYS = ("pushed_seq", "hqlast_seq", "pulled_seq:", "pair:", "seen:", "lww:", "applied_seq:")


def snapshot(db_file: str) -> tuple[str, int]:
    """A consistent copy of the main computer's database for a new shop
    computer, and the change-log position it is up to date with."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    src, dst = sqlite3.connect(db_file), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        src.close()
    try:
        seq = dst.execute("SELECT coalesce(max(seq), 0) FROM change_log").fetchone()[0]
        dst.execute("DELETE FROM change_log")
        dst.execute("DELETE FROM user_sessions")
        dst.execute("DELETE FROM app_sessions")
        dst.execute("DELETE FROM merge_log")
        dst.execute("DELETE FROM sync_id_map")
        for k in SYNC_KEYS:
            dst.execute("DELETE FROM sync_state WHERE key = ? OR key LIKE ?", (k, k + "%"))
        dst.execute("UPDATE shops SET token = ''")
        dst.execute("INSERT INTO sync_state(key, value) VALUES ('hqlast_seq', ?)", (str(seq),))
        dst.commit()
        dst.execute("VACUUM")
    finally:
        dst.close()
    return tmp, int(seq)


# ------------------------------------------------------------- trimming
KEEP_DAYS = 90


def prune(db: Session) -> int:
    """Drop change-log rows every computer already has and that are older than
    KEEP_DAYS (the audit trail shows the last KEEP_DAYS days)."""
    from datetime import timedelta
    from ..models import Shop, SyncState
    from .sync_capture import get_cursor
    cutoff = datetime.utcnow() - timedelta(days=KEEP_DAYS)
    if node.is_shop():
        upto = get_cursor(db, "pushed_seq")          # its own rows the main computer has
        stmt = text("DELETE FROM change_log WHERE seq <= :s AND created_at < :c")
    else:
        shops = db.execute(select(Shop.code).where(Shop.own_computer == True, Shop.active == True)).scalars().all()  # noqa: E712
        marks = []
        for code in shops:
            row = db.get(SyncState, f"pulled_seq:{code}")
            marks.append(int(row.value) if row and str(row.value).isdigit() else 0)
        upto = min(marks) if marks else db.execute(text("SELECT coalesce(max(seq), 0) FROM change_log")).scalar()
        stmt = text("DELETE FROM change_log WHERE seq <= :s AND created_at < :c")
    n = db.execute(stmt, {"s": upto, "c": cutoff}).rowcount or 0
    db.commit()
    return n
