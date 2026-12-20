"""The main computer and shop computers keeping one set of data (services/replicate.py)."""
import json
import os
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from optiflow.db import get_sessionmaker
from optiflow.main import app
from optiflow.models import ChangeLog, Customer, Product, Shop, StockRequest, SyncState
from optiflow.services import node, replicate
from optiflow.services.common import next_number


@contextmanager
def shop_computer(n: int = 7, code: str = "SH07"):
    old = {k: os.environ.get(k) for k in ("OPTIFLOW_MODE", "OPTIFLOW_SYNC_NODE", "OPTIFLOW_SHOP_ID")}
    os.environ.update(OPTIFLOW_MODE="shop", OPTIFLOW_SYNC_NODE=str(n), OPTIFLOW_SHOP_ID=code)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _db():
    return get_sessionmaker("main")()


def _drop(*objs):
    with _db() as db, replicate.local_upkeep():
        for cls, rid in objs:
            row = db.get(cls, rid)
            if row is not None:
                db.delete(row)
        db.commit()


def test_a_shop_computer_hands_out_its_own_ids_and_numbers():
    TestClient(app)                        # listeners installed by the app
    with shop_computer():
        with _db() as db:
            c = Customer(name="Shop Seven", phone="9000070001")
            db.add(c)
            db.commit()
            assert 7 * replicate.SPAN < c.id < 8 * replicate.SPAN
            assert next_number(db, StockRequest, "REQ") == "REQ-S7-000001"
            log = db.execute(select(ChangeLog).where(ChangeLog.entity == "customers")
                             .order_by(ChangeLog.seq.desc())).scalars().first()
            assert log.branch_id == "SH07" and json.loads(log.payload)["id"] == c.id
            cid = c.id
    # back on the main computer: its own ids stay below the shops' blocks, numbers in its own series
    with _db() as db:
        m = Customer(name="Main One", phone="9000070002")
        db.add(m)
        db.commit()
        assert m.id < replicate.SPAN
        assert "-S" not in next_number(db, StockRequest, "REQ")
        mid = m.id
    _drop((Customer, cid), (Customer, mid))


def test_a_shop_computer_cannot_change_what_the_main_computer_owns():
    TestClient(app)
    with shop_computer(), _db() as db:
        p = db.execute(select(Product)).scalars().first()
        p.price = 1
        with pytest.raises(node.MainOnly):
            db.flush()
        db.rollback()
        db.add(Product(sku="SHOP-MADE", name="Made at a shop", price=1, cost=1))
        with pytest.raises(node.MainOnly):
            db.flush()
        db.rollback()


def test_the_latest_change_to_a_field_wins_and_points_add_up():
    TestClient(app)
    with _db() as db:
        c = Customer(name="Field Test", phone="9000070003", place="Kochi", loyalty_points=100)
        db.add(c)
        db.commit()
        cid = c.id
        snap = replicate._snapshot(c)

    def change(at, origin, **fields):
        p = dict(snap, **fields, _changed=sorted(fields), _at=f"{at}|{origin}")
        if "loyalty_points" in fields:
            p["_was"] = {"loyalty_points": 100}
        return {"entity": "customers", "op": "update", "row_uuid": c.uuid, "payload": json.dumps(p)}

    with _db() as db:
        replicate.apply(db, [change("2026-12-13T10:00:05", "SH03", place="Thrissur")], "SH03")
        # an older change to the same field arrives later: it loses; its other field still counts
        replicate.apply(db, [change("2026-12-13T10:00:01", "SH02", place="Aluva", email="a@b.in")], "SH02")
        db.commit()
        row = db.get(Customer, cid)
        assert (row.place, row.email) == ("Thrissur", "a@b.in")
        # points given at two shops add up instead of one overwriting the other
        replicate.apply(db, [change("2026-12-13T10:01:00", "SH02", loyalty_points=150)], "SH02")
        replicate.apply(db, [change("2026-12-13T10:01:01", "SH03", loyalty_points=130)], "SH03")
        db.commit()
        assert db.get(Customer, cid).loyalty_points == 180
    _drop((Customer, cid))


def test_push_and_pull_between_the_computers():
    client = TestClient(app)
    with _db() as db:
        shop = db.execute(select(Shop).where(Shop.code == "SH02")).scalar_one()
        token = shop.token
        start = db.execute(select(ChangeLog.seq).order_by(ChangeLog.seq.desc())).scalars().first() or 0
    new = {"id": 2 * replicate.SPAN + 991, "uuid": "pushtest0001", "name": "From the Mall", "phone": "9000070004",
           "active": True, "loyalty_points": 0}
    batch = {"changes": [{"seq": 1, "txn": "t", "entity": "customers", "op": "insert", "row_uuid": "pushtest0001",
                          "payload": json.dumps(new)},
                         {"seq": 2, "txn": "t", "entity": "products", "op": "insert", "row_uuid": "evil",
                          "payload": json.dumps({"id": 2 * replicate.SPAN + 5, "sku": "EVIL", "name": "x"})}]}
    r = client.post("/sync/push", json=batch, headers={"X-Shop-Token": token})
    assert r.status_code == 200 and r.json()["applied"] == 1 and r.json()["rejected"] == 1
    # the same batch again (the answer got lost): nothing more happens
    r = client.post("/sync/push", json=batch, headers={"X-Shop-Token": token})
    assert r.json()["applied"] == 0
    with _db() as db:
        assert db.get(Customer, new["id"]).name == "From the Mall"
        assert db.execute(select(Product).where(Product.sku == "EVIL")).first() is None
    # another shop gets it; the Mall does not get its own change back; no shop gets a sync key
    with _db() as db:
        other = db.execute(select(Shop).where(Shop.code == "SH03")).scalar_one().token
        db.get(Shop, shop.id).address = "Mall Road"
        db.commit()
    got = client.post("/sync/pull", json={"since": start}, headers={"X-Shop-Token": other}).json()
    ents = [(c["entity"], json.loads(c["payload"]).get("id")) for c in got["changes"]]
    assert ("customers", new["id"]) in ents
    assert all("token" not in json.loads(c["payload"]) for c in got["changes"] if c["entity"] == "shops")
    mine = client.post("/sync/pull", json={"since": start}, headers={"X-Shop-Token": token}).json()
    assert ("customers", new["id"]) not in [(c["entity"], json.loads(c["payload"]).get("id")) for c in mine["changes"]]
    assert client.post("/sync/pull", json={"since": 0}, headers={"X-Shop-Token": "nope"}).status_code == 401
    _drop((Customer, new["id"]))


def test_pairing_gives_a_new_computer_its_key_and_a_copy():
    client = TestClient(app)
    client.post("/login", data={"username": "admin", "password": "OptiFlow#Admin1"})
    r = client.post("/sync/pair-code/3", follow_redirects=False)
    assert r.status_code == 303
    code = r.headers["location"].split("code=")[1].split("&")[0]
    assert client.post("/sync/pair", json={"code": "WRONG000"}).status_code == 403
    info = client.post("/sync/pair", json={"code": code}).json()
    assert info["shop_code"] == "SH03" and info["node"] == 3 and info["token"]
    assert client.post("/sync/pair", json={"code": code}).status_code == 403          # once only
    snap = client.get("/sync/snapshot", headers={"X-Shop-Token": info["token"]})
    assert snap.status_code == 200 and snap.content[:15] == b"SQLite format 3"
    import sqlite3
    import tempfile
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.write(snap.content)
    f.close()
    c = sqlite3.connect(f.name)
    assert c.execute("select count(*) from shops where token != ''").fetchone()[0] == 0
    assert c.execute("select count(*) from user_sessions").fetchone()[0] == 0
    assert int(c.execute("select value from sync_state where key='hqlast_seq'").fetchone()[0]) > 0
    c.close()
    os.remove(f.name)
    with _db() as db:
        s3 = db.get(Shop, 3)
        assert s3.own_computer
        s3.own_computer = False            # leave the other tests' shop as it was
        db.commit()


def test_a_computer_paired_again_from_scratch_has_its_first_changes_taken():
    """A wiped shop computer counts its changes from 1 again: the main computer must not
    take them for ones it already has."""
    from optiflow.routers.sync_api import new_pair_code
    client = TestClient(app)

    def send(seq, rid, name):
        row = {"id": rid, "uuid": f"again{rid}", "name": name, "phone": "9000070044", "active": True,
               "loyalty_points": 0}
        r = client.post("/sync/push", headers={"X-Shop-Token": token}, json={"changes": [
            {"seq": seq, "txn": "t", "entity": "customers", "op": "insert", "row_uuid": row["uuid"],
             "payload": json.dumps(row)}]})
        assert r.status_code == 200
        return r.json()["applied"]

    with _db() as db:
        shop = db.execute(select(Shop).where(Shop.code == "SH02")).scalar_one()
        token, was = shop.token, shop.own_computer
    first, second = 2 * replicate.SPAN + 881, 2 * replicate.SPAN + 882
    assert send(500, first, "Before the wipe") == 1
    with _db() as db:
        code = new_pair_code(db, db.execute(select(Shop).where(Shop.code == "SH02")).scalar_one())
        db.commit()
    assert client.post("/sync/pair", json={"code": code}).status_code == 200
    assert send(1, second, "After the wipe") == 1
    assert send(1, second, "After the wipe") == 0      # sent twice is still applied once
    _drop((Customer, first), (Customer, second))
    with _db() as db, replicate.local_upkeep():
        db.execute(select(Shop).where(Shop.code == "SH02")).scalar_one().own_computer = was
        db.commit()


def test_old_change_log_rows_are_trimmed_once_every_shop_has_them():
    from datetime import datetime, timedelta
    TestClient(app)
    with _db() as db:
        old = datetime.utcnow() - timedelta(days=120)
        db.add(ChangeLog(branch_id="HQ", txn="old", entity="customers", op="update", row_uuid="", payload="{}",
                         created_at=old))
        db.commit()
        seq = db.execute(select(ChangeLog.seq).order_by(ChangeLog.seq.desc())).scalars().first()
        s2 = db.get(Shop, 2)
        s2.own_computer = True
        db.merge(SyncState(key="pulled_seq:SH02", value=str(seq - 1)))
        db.commit()
        replicate.prune(db)
        assert db.get(ChangeLog, seq) is not None          # the Mall has not taken it yet
        db.merge(SyncState(key="pulled_seq:SH02", value=str(seq)))
        db.commit()
        replicate.prune(db)
        assert db.get(ChangeLog, seq) is None
        db.get(Shop, 2).own_computer = False
        db.commit()


def test_only_the_main_computer_makes_new_ledger_accounts():
    """A shop computer making its own copy would give the account another id, and
    what it books there would point at nothing on the main computer."""
    from optiflow.models import Account
    from optiflow.seed import seed_if_empty
    TestClient(app)

    def ids():
        with _db() as db:
            return db.execute(select(Account.id).where(Account.code == "9500")).scalars().all()

    with _db() as db, replicate.local_upkeep():
        acc = db.execute(select(Account).where(Account.code == "9500")).scalar_one()
        kept = {c.name: getattr(acc, c.name) for c in Account.__table__.columns}
        db.delete(acc)                     # as before an update that brings this account
        db.commit()
    try:
        with shop_computer(), replicate.local_upkeep():
            seed_if_empty()                # what every start of the app runs
        assert ids() == []
        # it comes from the main computer, with the main computer's id
        change = {"entity": "accounts", "op": "insert", "row_uuid": kept["uuid"], "payload": json.dumps(kept)}
        with shop_computer(), _db() as db:
            assert replicate.apply(db, [change], "HQ")["applied"] == 1
            db.commit()
        assert ids() == [kept["id"]]
    finally:
        with _db() as db, replicate.local_upkeep():
            if not db.get(Account, kept["id"]):
                db.execute(Account.__table__.delete().where(Account.code == "9500"))
                db.add(Account(**kept))
                db.commit()


def test_the_packaged_program_restarts_with_its_own_files(monkeypatch):
    """After pairing, the new copy must unpack its own files: the old copy
    deletes the ones it was using as it closes."""
    import sys
    import threading
    from optiflow.routers import setup_rt
    started, closed = [], threading.Event()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["OptiFlow.exe", "--port", "8001"])
    monkeypatch.setattr(setup_rt.time, "sleep", lambda s: None)
    monkeypatch.setattr(setup_rt.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw["env"])))
    monkeypatch.setattr(setup_rt.os, "_exit", lambda code: closed.set())
    setup_rt._restart_soon()
    assert closed.wait(5)
    cmd, env = started[0]
    assert cmd[:3] == ["OptiFlow.exe", "--port", "8001"]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1" and env["OPTIFLOW_MODE"] == "shop"
