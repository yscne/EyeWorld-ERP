"""Bring the data of an earlier (unzipped) install into the installed program.

Windows setup runs this with the old program stopped:

    OptiFlow.exe --home C:\\ProgramData\\SilvanEyeWorld --carry-over C:\\SilvanEyeWorld

The old folder is only read. Everything is copied next to the new place first
and checked there; the new data folder appears in one step at the very end, so
a failure leaves the new place empty and the old folder as it was.

Nothing here may import optiflow.config: importing it creates a data folder.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

KEEP_BEFORE_UPDATE = 3
_SIDE_FILES = ("-wal", "-shm", "-journal")


class CarryOverError(Exception):
    """Why the data was not brought over, in words for the person at the computer."""


def databases(home: Path) -> list[Path]:
    return sorted((home / "data").glob("*.db"))


def has_data(home: Path) -> bool:
    return bool(databases(home)) or any((home / "data").glob("*.db.pending"))


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def _copy(src: Path, dst: Path) -> None:
    """Copy one file and make sure the copy is the same and the original stood still."""
    before = src.stat()
    shutil.copy2(src, dst)
    after = src.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or _digest(src) != _digest(dst):
        raise CarryOverError(f"{src.name} changed while it was being copied. Close the earlier version "
                             "of Silvan Eye World and run setup again.")


def _check(db: Path) -> None:
    """Open the copy (which takes in saves still waiting in its -wal file) and check it."""
    try:
        con = sqlite3.connect(str(db))
        try:
            found = con.execute("PRAGMA integrity_check").fetchone()[0]
            if found != "ok":
                raise CarryOverError(f"{db.name} in the earlier version is damaged ({found[:120]}).")
            busy = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy:
                raise CarryOverError(f"{db.name} could not be checked.")
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise CarryOverError(f"{db.name} in the earlier version is damaged ({e}).") from e


def carry_over(old: Path, home: Path) -> list[str]:
    """Copy the old install's settings and data to `home`. Returns the databases brought over."""
    old, home = Path(old).resolve(), Path(home).resolve()
    if old == home:
        raise CarryOverError("The earlier version's folder and the new one are the same.")
    if has_data(home):
        raise CarryOverError(f"There is already data in {home / 'data'}. Nothing was changed.")
    if not databases(old):
        raise CarryOverError(f"There is no Silvan Eye World data in {old}.")

    files = [p for p in (old / "data").rglob("*") if p.is_file()]
    home.mkdir(parents=True, exist_ok=True)
    need = sum(p.stat().st_size for p in files)
    if shutil.disk_usage(home).free < need * 2 + (200 << 20):
        raise CarryOverError(f"Not enough free space: about {need * 2 // (1 << 20) + 200} MB is needed.")

    staging = home / f"carry-over-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        new_data = staging / "data"
        new_data.mkdir(parents=True)
        for src in files:
            if src.name.endswith("-shm"):
                continue                # rebuilt from the -wal file when the copy is opened
            dst = new_data / src.relative_to(old / "data")
            dst.parent.mkdir(parents=True, exist_ok=True)
            _copy(src, dst)
        names = [p.name for p in sorted(new_data.glob("*.db"))]
        for name in names:
            _check(new_data / name)
            for side in _SIDE_FILES:
                (new_data / f"{name}{side}").unlink(missing_ok=True)
        if (old / "config.yaml").is_file():
            _copy(old / "config.yaml", staging / "config.yaml")
            os.replace(staging / "config.yaml", home / "config.yaml")
        target = home / "data"
        if target.exists():
            if any(target.iterdir()):
                os.replace(target, home / f"data-empty-{datetime.now():%Y%m%d-%H%M%S}")
            else:
                target.rmdir()
        os.replace(new_data, target)    # last: from here on the data is there
        return names
    except OSError as e:
        raise CarryOverError(f"Could not copy the data: {e}") from e
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def before_update(home: Path) -> Path | None:
    """A copy of every database before a newer version first opens it. The last three are kept."""
    dbs = databases(home)
    if not dbs:
        return None
    parent = home / "data" / "backups" / "before-update"
    folder = parent / f"{datetime.now():%Y-%m-%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    for db in dbs:
        src, out = sqlite3.connect(str(db)), sqlite3.connect(str(folder / db.name))
        try:
            src.backup(out)             # SQLite's own copy: safe while the program is running
        finally:
            out.close()
            src.close()
    for p in sorted(parent.iterdir())[:-KEEP_BEFORE_UPDATE]:
        shutil.rmtree(p, ignore_errors=True)
    return folder
