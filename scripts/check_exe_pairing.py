"""Check a built program the way a shop gets set up: run one copy as the main
computer, pair a second as a shop computer, and make sure the shop copy comes
back by itself and syncs. Used before a release is published.

    python scripts/check_exe_pairing.py dist/OptiFlow/OptiFlow.exe

It also runs against the source, on any computer:

    python scripts/check_exe_pairing.py run_optiflow.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

MAIN, SHOP = 8066, 8067
ADMIN = {"username": "admin", "password": "OptiFlow#Admin1"}     # a new install's starting password
_started: list[subprocess.Popen] = []


def url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def start(exe: Path, folder: Path, port: int) -> None:
    """One computer: the program run the way the Windows setup runs it, with a folder of its own."""
    folder.mkdir()
    program = [sys.executable, str(exe)] if exe.suffix == ".py" else [str(exe)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPTIFLOW")}
    p = subprocess.Popen([*program, "--supervise", "--home", str(folder), "--host", "127.0.0.1", "--port", str(port),
                          "--no-browser"], cwd=folder, env=env,
                         stdin=subprocess.DEVNULL, stdout=open(folder / "log.txt", "w"), stderr=subprocess.STDOUT)
    _started.append(p)


def until(what: str, check, seconds: int = 120):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if got := check():
                print("[OK]", what, flush=True)
                return got
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1)
    raise SystemExit(f"[FAILED] {what}")


def mode(port: int) -> str:
    return httpx.get(url(port) + "/healthz", timeout=5).json()["mode"]


def signed_in(port: int) -> httpx.Client:
    c = httpx.Client(base_url=url(port), timeout=60)
    r = c.post("/login", data=ADMIN)
    if r.headers.get("location") != "/dashboard":
        raise SystemExit(f"[FAILED] sign in on port {port}: {r.status_code}")
    return c


def shop_is_back(folder: Path) -> bool:
    """Its new database is opened only by the restarted program, which renames the download into place."""
    data = folder / "data"
    return (data / "optiflow_shop.db").exists() and not (data / "optiflow_shop.db.pending").exists() and mode(SHOP) == "shop"


def main() -> None:
    exe = Path(sys.argv[1]).resolve()
    work = Path(tempfile.mkdtemp(prefix="optiflow-pairing-"))
    try:
        start(exe, work / "main", MAIN)
        until("main computer starts", lambda: mode(MAIN) == "hq")
        httpx.post(url(MAIN) + "/setup/main", timeout=60)
        hq = signed_in(MAIN)
        code = re.search(r"code=(\w+)", hq.post("/sync/pair-code/2").headers["location"])[1]

        start(exe, work / "shop", SHOP)
        until("shop computer starts", lambda: mode(SHOP) == "hq")
        httpx.post(url(SHOP) + "/setup/shop", data={"address": url(MAIN), "code": code}, timeout=180)
        # it already calls itself a shop in its last second, so wait for the restarted one to answer as paired
        until("shop computer restarts by itself after pairing", lambda: shop_is_back(work / "shop"))
        shop = signed_in(SHOP)
        until("shop computer is online", lambda: shop.get("/sync/status").json()["online"])

        r = shop.post("/customers/new", data={"name": "Pairing Check", "phone": "9000012345", "age": "30",
                                              "gender": "m", "place": "Kochi"})
        if r.status_code != 303:
            raise SystemExit(f"[FAILED] save a customer at the shop: {r.status_code} {r.text[:300]}")
        until("the shop's customer reaches the main computer",
              lambda: "Pairing Check" in hq.get("/customers", params={"q": "Pairing Check"}).text.split("<tbody", 1)[-1])
    except BaseException:
        for log in [*work.glob("*/log.txt"), *work.glob("*/logs/*.log")]:
            print(f"--- {log}\n" + log.read_text(errors="replace")[-3000:], flush=True)
        raise
    finally:
        stop()


def stop() -> None:
    """Each server closes with the process that looks after it."""
    for p in _started:
        p.kill()
        p.wait(15)


if __name__ == "__main__":
    main()
