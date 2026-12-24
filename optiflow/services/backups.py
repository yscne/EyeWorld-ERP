"""A copy of this computer's database every day.

Copies go to data/backups (the last 14 are kept). If config.yaml has
backup.extra_folder (a USB drive, or a Google Drive / OneDrive folder), each
copy is also written there.
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from .. import config

log = logging.getLogger("optiflow.backup")
KEEP = 14
_last: dict = {"at": None, "file": "", "error": "", "extra": ""}


def folder() -> Path:
    p = config.DATA_DIR / "backups"
    p.mkdir(parents=True, exist_ok=True)
    return p


def extra_folder() -> str:
    return str((config.load_config().get("backup") or {}).get("extra_folder") or "").strip()


def make() -> Path:
    """Back up now. Safe while the app is in use (SQLite's own backup)."""
    stamp = datetime.now().strftime("%Y-%m-%d")
    name = f"{config.mode()}-{stamp}.db"
    dst = folder() / name
    tmp = dst.with_suffix(".tmp")
    src = sqlite3.connect(str(config.db_path()))
    out = sqlite3.connect(str(tmp))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    os.replace(tmp, dst)
    old = sorted(folder().glob(f"{config.mode()}-*.db"))
    for f in old[:-KEEP]:
        f.unlink(missing_ok=True)
    _last.update(at=datetime.now(), file=str(dst), error="", extra="")
    extra = extra_folder()
    if extra:
        try:
            Path(extra).mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, Path(extra) / name)
            _last["extra"] = str(Path(extra) / name)
            photos = config.DATA_DIR / "product_photos"
            if photos.is_dir():        # the app's product photos are files, not in the database
                shutil.copytree(photos, Path(extra) / "product_photos", dirs_exist_ok=True)
        except OSError as e:
            _last["error"] = f"could not copy to {extra}: {e}"
    return dst


def last() -> dict:
    if _last["at"] is None:
        files = sorted(folder().glob(f"{config.mode()}-*.db"))
        if files:
            _last.update(at=datetime.fromtimestamp(files[-1].stat().st_mtime), file=str(files[-1]))
    return dict(_last)


def start() -> None:
    if os.environ.get("OPTIFLOW_NO_BACKUP") == "1":
        return

    def run():
        time.sleep(60)
        while True:
            try:
                today = datetime.now().strftime("%Y-%m-%d")
                if not (folder() / f"{config.mode()}-{today}.db").exists():
                    make()
                    from ..db import session_scope
                    from . import replicate
                    with session_scope() as db:
                        replicate.prune(db)
            except Exception as e:
                _last["error"] = str(e)[:200]
                log.exception("daily backup failed")
            time.sleep(3600)

    threading.Thread(target=run, name="optiflow-backup", daemon=True).start()
