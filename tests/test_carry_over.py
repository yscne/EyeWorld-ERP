"""Windows setup brings the data of an earlier, unzipped install along."""
import hashlib
import sqlite3

import pytest

from optiflow.services import carry_over as co


def _rows(db):
    con = sqlite3.connect(db)
    try:
        return [r[0] for r in con.execute("select name from customers order by name")]
    finally:
        con.close()


def _state(folder):
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def old(tmp_path):
    """An earlier install whose newest save is still in the -wal file, as after a power cut."""
    live, old = tmp_path / "live", tmp_path / "old"
    live.mkdir()
    (old / "data" / "backups").mkdir(parents=True)
    con = sqlite3.connect(live / "optiflow_hq.db")
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("create table customers (name text)")
    con.execute("insert into customers values ('Anu')")
    con.commit()
    con.execute("pragma wal_checkpoint(truncate)")
    con.execute("insert into customers values ('Binu')")
    con.commit()
    for p in live.iterdir():
        (old / "data" / p.name).write_bytes(p.read_bytes())
    con.close()
    (old / "data" / ".secret_key").write_text("s3cret")
    (old / "data" / "backups" / "hq-2026-12-01.db").write_bytes(b"old copy")
    (old / "config.yaml").write_text("mode: hq\n")
    return old


def test_everything_comes_along_and_the_old_folder_is_untouched(old, tmp_path):
    assert (old / "data" / "optiflow_hq.db-wal").stat().st_size > 0
    before, home = _state(old), tmp_path / "home"
    assert co.carry_over(old, home) == ["optiflow_hq.db"]
    assert _rows(home / "data" / "optiflow_hq.db") == ["Anu", "Binu"]
    assert (home / "data" / ".secret_key").read_text() == "s3cret"
    assert (home / "data" / "backups" / "hq-2026-12-01.db").read_bytes() == b"old copy"
    assert (home / "config.yaml").read_text() == "mode: hq\n"
    assert _state(old) == before
    assert sorted(p.name for p in home.iterdir()) == ["config.yaml", "data"]


def test_a_shop_waiting_to_restart_after_pairing_keeps_its_download(old, tmp_path):
    (old / "data" / "optiflow_shop.db.pending").write_bytes(b"downloaded")
    co.carry_over(old, tmp_path / "home")
    assert (tmp_path / "home" / "data" / "optiflow_shop.db.pending").read_bytes() == b"downloaded"


def test_existing_data_is_never_replaced(old, tmp_path):
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    (home / "data" / "optiflow_shop.db").write_bytes(b"in use")
    before = _state(home)
    with pytest.raises(co.CarryOverError, match="already data"):
        co.carry_over(old, home)
    assert _state(home) == before


def test_a_damaged_database_stops_it_and_leaves_the_new_place_empty(old, tmp_path):
    for name in ("optiflow_hq.db-wal", "optiflow_hq.db-shm"):
        (old / "data" / name).unlink()
    (old / "data" / "optiflow_hq.db").write_bytes(b"not a database" * 500)
    home = tmp_path / "home"
    with pytest.raises(co.CarryOverError, match="damaged"):
        co.carry_over(old, home)
    assert list(home.iterdir()) == []


def test_a_file_still_being_written_stops_it(old, tmp_path, monkeypatch):
    real = co.shutil.copy2

    def copy_while_running(src, dst):
        real(src, dst)
        with open(src, "ab") as f:
            f.write(b"more")

    monkeypatch.setattr(co.shutil, "copy2", copy_while_running)
    with pytest.raises(co.CarryOverError, match="changed while"):
        co.carry_over(old, tmp_path / "home")
    assert not (tmp_path / "home" / "data").exists()


def test_a_folder_without_data_is_refused(tmp_path):
    (tmp_path / "old").mkdir()
    with pytest.raises(co.CarryOverError, match="no Silvan Eye World data"):
        co.carry_over(tmp_path / "old", tmp_path / "home")


def test_an_update_keeps_a_copy_first(old, tmp_path):
    home = tmp_path / "home"
    assert co.before_update(home) is None
    co.carry_over(old, home)
    made = co.before_update(home)
    assert _rows(made / "optiflow_hq.db") == ["Anu", "Binu"]
