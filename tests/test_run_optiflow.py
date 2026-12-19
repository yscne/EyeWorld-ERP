"""How the installed program is started: its own folder, and kept running."""
import sqlite3

import pytest

import run_optiflow as ro


def _exits(monkeypatch, *args):
    monkeypatch.setattr(ro.sys, "argv", ["OptiFlow.exe", *args])
    with pytest.raises(SystemExit) as e:
        ro.main()
    return e.value.code


def test_the_server_is_started_again_when_it_asks_and_after_a_crash(monkeypatch):
    codes, started, waits = [ro.RESTART, 1, 1, 0], [], []

    class Server:
        def __init__(self, cmd, env, **kw):
            started.append((cmd, env))

        def wait(self):
            return codes.pop(0)

    monkeypatch.setattr(ro.subprocess, "Popen", Server)
    monkeypatch.setattr(ro.time, "sleep", waits.append)
    assert _exits(monkeypatch, "--supervise", "--port", "8001") == 0
    assert len(started) == 4
    cmd, env = started[0]
    assert cmd[-2:] == ["--port", "8001"] and "--supervise" not in cmd
    assert env["OPTIFLOW_SUPERVISED"] == str(ro.os.getpid())
    assert waits == [4, 8]          # at once after pairing, then more slowly while it keeps failing


def test_pairing_asks_the_supervisor_for_a_restart(monkeypatch):
    import threading
    from optiflow.routers import setup_rt
    closed, codes = threading.Event(), []
    monkeypatch.setenv("OPTIFLOW_SUPERVISED", "1")
    monkeypatch.setattr(setup_rt.time, "sleep", lambda s: None)
    monkeypatch.setattr(setup_rt.subprocess, "Popen", lambda *a, **k: pytest.fail("started a second copy"))
    monkeypatch.setattr(setup_rt.os, "_exit", lambda code: (codes.append(code), closed.set()))
    setup_rt._restart_soon()
    assert closed.wait(5) and codes == [ro.RESTART]


def test_setup_steps_write_what_happened(monkeypatch, tmp_path):
    old, home = tmp_path / "old", tmp_path / "home"
    (old / "data").mkdir(parents=True)
    con = sqlite3.connect(old / "data" / "optiflow_hq.db")
    con.execute("create table t (a)")
    con.commit()
    con.close()
    result = home / "logs" / "setup-result.txt"
    assert _exits(monkeypatch, "--home", str(home), "--before-update") == 0
    assert "No data" in result.read_text()
    assert _exits(monkeypatch, "--home", str(home), "--carry-over", str(old)) == 0
    assert result.read_text() == "Brought over: optiflow_hq.db"
    assert _exits(monkeypatch, "--home", str(home), "--carry-over", str(old)) == 1
    assert "already data" in result.read_text()
    assert _exits(monkeypatch, "--home", str(home), "--before-update") == 0
    assert list(home.glob("data/backups/before-update/*/optiflow_hq.db"))


def test_only_this_computer_is_told_the_main_address(monkeypatch):
    from fastapi.testclient import TestClient
    from optiflow import config
    from optiflow.main import app
    from optiflow.services import node
    monkeypatch.setattr(config, "is_shop", lambda: True)
    monkeypatch.setattr(node, "main_url", lambda: "http://100.1.2.3:8001")
    here = TestClient(app, client=("127.0.0.1", 5000)).get("/healthz").json()
    other = TestClient(app, client=("192.168.1.9", 5000)).get("/healthz").json()
    assert here["main_url"] == "http://100.1.2.3:8001" and "main_url" not in other
