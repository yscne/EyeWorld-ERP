"""Database engines and session management for OptiFlow.

Two independent SQLite databases:
  - main.db  : the node's operational data (mode-dependent path from config)
  - engines.db: sync engine state (outbox, cursors, merge queue)

SQLite is opened with WAL + a 60s busy timeout so a sync agent and web
workers can share the file safely.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from . import config

_engines: dict[str, object] = {}
_sessions: dict[str, sessionmaker] = {}
_lock = threading.RLock()  # reentrant: get_sessionmaker -> get_engine


def _make_engine(url: str):
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 60},
        pool_pre_ping=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _rec):  # pragma: no cover
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=60000")
        cur.close()

    return engine


def _take_waiting_copy(path) -> None:
    """A new shop computer downloaded its starting copy from the main computer:
    put it in place before the database is opened."""
    import os
    waiting = f"{path}.pending"
    if not os.path.exists(waiting):
        return
    for extra in ("-wal", "-shm"):
        if os.path.exists(f"{path}{extra}"):
            os.remove(f"{path}{extra}")
    if os.path.exists(path):
        os.replace(path, f"{path}.before-pairing")
    os.replace(waiting, path)


def get_engine(which: str = "main"):
    with _lock:
        if which not in _engines:
            if which == "main":
                _take_waiting_copy(config.db_path())
                url = f"sqlite:///{config.db_path()}"
            elif which == "engines":
                url = f"sqlite:///{config.engine_path()}"
            else:
                raise ValueError(f"unknown engine: {which}")
            _engines[which] = _make_engine(url)
        return _engines[which]


def get_sessionmaker(which: str = "main") -> sessionmaker:
    with _lock:
        if which not in _sessions:
            _sessions[which] = sessionmaker(
                bind=get_engine(which), expire_on_commit=False, autoflush=False
            )
        return _sessions[which]


@contextmanager
def session_scope(which: str = "main") -> Session:
    s = get_sessionmaker(which)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_main_session():
    """FastAPI dependency."""
    s = get_sessionmaker("main")()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
