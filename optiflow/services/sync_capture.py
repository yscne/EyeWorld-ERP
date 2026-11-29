"""Change capture: writes an outbox entry for every mutating transaction.

Row snapshots are JSON of column values (uuid-keyed). The sync service ships
these to HQ; the merge engine applies them with domain rules.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Base, ChangeLog

MAPPER_REGISTRY: dict[str, type] = {}


def register_sync_models() -> None:
    """Snapshot mapper tables -> model classes for sync."""
    for mapper in Base.registry.mappers:
        cls = mapper.class_
        table = cls.__tablename__
        if table in {"change_log", "sync_state", "merge_log"}:
            continue
        MAPPER_REGISTRY[table] = cls


def capture(session: Session, instance, op: str = "insert", txn: str | None = None) -> None:
    """Record a row change into the outbox (same DB transaction)."""
    table = instance.__tablename__
    if table in {"change_log", "sync_state", "merge_log"}:
        return
    payload = {}
    for col in instance.__table__.columns:
        val = getattr(instance, col.name)
        if isinstance(val, datetime):
            val = val.isoformat()
        payload[col.name] = val
    # Write time for last-writer-wins on rows whose model has no updated_at
    # (merge.py prefers this over the row's created_at, which never moves).
    payload["_captured_at"] = datetime.utcnow().isoformat()
    session.add(ChangeLog(
        branch_id=_branch_id(),
        txn=txn or _current_txn(),
        entity=table,
        op=op,
        row_uuid=getattr(instance, "uuid", "") or "",
        payload=json.dumps(payload, default=str),
    ))


from contextvars import ContextVar

_TXN_STACK: ContextVar[tuple[str, ...]] = ContextVar("optiflow_txn_stack", default=())


def _current_txn() -> str:
    st = _TXN_STACK.get()
    return st[-1] if st else "adhoc"


class txn:
    """with txn("sale_abc"):  — groups all captured rows into one changeset."""

    def __init__(self, name: str | None = None) -> None:
        self.name = name or f"t-{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}"
        self._tok = None

    def __enter__(self) -> str:
        st = _TXN_STACK.get()
        self._tok = _TXN_STACK.set(st + (self.name,))
        return self.name

    def __exit__(self, *exc) -> None:
        if self._tok is not None:
            _TXN_STACK.reset(self._tok)


def _branch_id() -> str:
    return config.mode()  # "hq" or "shop"


def since(session: Session, last_seq: int, limit: int = 500) -> list[ChangeLog]:
    stmt = select(ChangeLog).where(ChangeLog.seq > last_seq).order_by(ChangeLog.seq).limit(limit)
    return list(session.execute(stmt).scalars())


def mark_pushed(session: Session, key: str, value: str) -> None:
    from ..models import SyncState
    row = session.get(SyncState, key)
    if row:
        row.value = value
    else:
        session.add(SyncState(key=key, value=value))


def get_cursor(session: Session, key: str) -> int:
    from ..models import SyncState
    row = session.get(SyncState, key)
    return int(row.value) if row else 0
