"""The setup file on a Windows computer: bring an earlier version's data along, update,
recover from a crash, remove, install again, refuse damaged data, pair as a shop.

    python windows/checks/check_setup.py <setup.exe> <zip of the earlier version> <OptiFlow.exe>
"""
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from common import (APP, HOME, PORT, URL, add_customer, check, has_customer, health, main, ok, ps, run, setup, signed_in,
                    until, visible_windows)

SETUP, OLD_ZIP, SERVER = (Path(a).resolve() for a in sys.argv[1:4])
OLD = Path(r"C:\Eye World Old")           # not the folder in the guide: setup has to find it
MAIN = 8066
TASK = "Get-ScheduledTask -TaskName SilvanEyeWorld"


def listening_program() -> str:
    return ps(f"(Get-Process -Id (Get-NetTCPConnection -LocalPort {PORT} -State Listen)[0].OwningProcess).Path")


def earlier_version() -> None:
    with zipfile.ZipFile(OLD_ZIP) as z:
        z.extractall(OLD)
    run("cmd", "/c", str(OLD / "register-startup.bat"), expect=None)
    if ps("if (" + TASK + " -ErrorAction SilentlyContinue) {'yes'}") == "yes":
        ps("Start-ScheduledTask -TaskName SilvanEyeWorld")
        ok("earlier version runs from its own start-up task")
    else:       # as when start.bat was used
        subprocess.Popen([str(OLD / "OptiFlow.exe"), "--port", str(PORT), "--no-browser"], cwd=OLD,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    until("earlier version answers", health)
    httpx.post(URL + "/setup/main", timeout=60)
    add_customer(signed_in(), "Carried Over")


def bring_along() -> None:
    setup(SETUP)
    until("new version answers", health)
    check(has_customer(signed_in(), "Carried Over"), "the earlier version's customer is in the new one")
    check(listening_program().lower() == str(APP / "server" / "OptiFlow.exe").lower(), "the new program is the one running",
          listening_program())
    con = sqlite3.connect(f"file:{(OLD / 'data' / 'optiflow_hq.db').as_posix()}?mode=ro", uri=True)
    kept = con.execute("select count(*) from customers where name = 'Carried Over'").fetchone()[0]
    con.close()
    check(kept == 1 and (OLD / "OptiFlow.exe").exists(), "the earlier folder still has everything")


def task_is_right() -> None:
    got = ps(f"$t = {TASK}; $s = $t.Settings; @($t.Actions[0].Execute, $s.ExecutionTimeLimit, $s.DisallowStartIfOnBatteries, "
             "$s.StopIfGoingOnBatteries, $s.Priority, $t.Principal.UserId, $t.Triggers[0].CimClass.CimClassName, $t.State) -join '|'")
    want = f"{APP / 'server' / 'OptiFlow.exe'}|PT0S|False|False|4|SYSTEM|MSFT_TaskBootTrigger|Running"
    check(got.lower() == want.lower(), "start-up task is right", f"got  {got}\nwant {want}")


def data_is_private() -> None:
    who = ps(f"((Get-Acl '{HOME / 'data'}').Access | ForEach-Object {{ $_.IdentityReference.Value }} | Sort-Object -Unique) -join '|'")
    check(who == r"BUILTIN\Administrators|NT AUTHORITY\SYSTEM", "only Windows and administrators can open the data", who)


def crash() -> None:
    pid = ps(f"(Get-NetTCPConnection -LocalPort {PORT} -State Listen)[0].OwningProcess")
    run("taskkill", "/F", "/PID", pid)
    until("it comes back by itself after a crash",
          lambda: health() and ps(f"(Get-NetTCPConnection -LocalPort {PORT} -State Listen)[0].OwningProcess") != pid)


def remove() -> None:
    subprocess.run([str(APP / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
    until("removing it stops it", lambda: not ps("(Get-Process OptiFlow -ErrorAction SilentlyContinue).Id", expect=None))
    check(not ps(f"({TASK} -ErrorAction SilentlyContinue).TaskName"), "no start-up task is left")
    check((HOME / "data" / "optiflow_hq.db").exists(), "removing it keeps the data")


def damaged() -> None:
    bad = Path(r"C:\Damaged")
    (bad / "data").mkdir(parents=True)
    (bad / "data" / "optiflow_hq.db").write_bytes(b"not a database" * 999)
    setup(SETUP, f"/CARRYOVER={bad}", expect=20)
    check(not (HOME / "data").exists(), "damaged data is refused and the new place stays empty")
    check("damaged" in (HOME / "logs" / "setup-result.txt").read_text(), "and setup says why")
    remove_program_only()


def remove_program_only() -> None:
    subprocess.run([str(APP / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
    until("program removed", lambda: not (APP / "server").exists())


def pair_as_shop() -> None:
    folder = Path(r"C:\Main Computer")
    folder.mkdir()
    main_pc = subprocess.Popen([str(SERVER), "--supervise", "--home", str(folder), "--host", "127.0.0.1",
                                "--port", str(MAIN), "--no-browser"])
    try:
        until("a main computer runs next to it", lambda: health(MAIN))
        httpx.post(f"http://127.0.0.1:{MAIN}/setup/main", timeout=60)
        hq = signed_in(MAIN)
        code = re.search(r"code=(\w+)", hq.post("/sync/pair-code/2").headers["location"])[1]
        httpx.post(URL + "/setup/shop", data={"address": f"http://127.0.0.1:{MAIN}", "code": code}, timeout=300)
        db = HOME / "data" / "optiflow_shop.db"
        until("the installed copy restarts as a shop", lambda: db.exists() and not Path(f"{db}.pending").exists()
              and health()["mode"] == "shop")
        check(health().get("main_url") == f"http://127.0.0.1:{MAIN}", "it knows the main computer's address")
        shop = signed_in()
        until("it is online", lambda: shop.get("/sync/status").json()["online"])
        add_customer(shop, "From The Shop")
        until("its customer reaches the main computer", lambda: has_customer(hq, "From The Shop"))
        check(ps(f"({TASK}).State") == "Running", "the start-up task still looks after it")
    finally:
        main_pc.kill()


def body() -> None:
    earlier_version()
    bring_along()
    task_is_right()
    data_is_private()
    check(ps("(Get-NetFirewallRule -Name SilvanEyeWorld).Enabled") == "True", "the firewall lets the shops in")
    check(visible_windows("OptiFlow.exe") == [], "no window belongs to the background program", visible_windows("OptiFlow.exe"))
    crash()

    setup(SETUP)
    until("it answers after an update", health)
    check(has_customer(signed_in(), "Carried Over"), "an update keeps the data")
    check(list(HOME.glob("data/backups/before-update/*/optiflow_hq.db")), "an update backs the data up first")

    remove()
    setup(SETUP)
    until("it answers after installing again", health)
    check(has_customer(signed_in(), "Carried Over"), "installing again finds the data")

    remove()
    shutil.rmtree(HOME)
    damaged()

    shutil.rmtree(HOME)
    shutil.rmtree(OLD)
    setup(SETUP)
    until("a new computer answers", health)
    check(httpx.get(URL + "/", timeout=30, follow_redirects=True).url.path == "/setup", "a new computer asks what it is")
    r = httpx.post(URL + "/login", data={"username": "admin", "password": "x"}, timeout=30, follow_redirects=True)
    check((r.status_code, r.url.path) == (200, "/setup"), "also when somebody signs in from a page left open", f"{r.status_code} {r.url}")
    pair_as_shop()


main(body)
