"""First start on a new computer: is this the main computer or a shop computer?

A shop computer is paired with a code made on the main computer. It then
downloads a full copy of the data, restarts itself as a shop computer and
from then on keeps in step with the main computer by itself.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from .. import config
from ..db import session_scope
from ..web import templates

router = APIRouter()
_needed: bool | None = None


def setup_needed() -> bool:
    """Only a brand-new install that has not been told what it is yet."""
    global _needed
    if _needed is False:
        return False
    if config.is_shop() or (config.load_config().get("node") or {}).get("role") or os.environ.get("OPTIFLOW_TEST_MODE") == "1":
        _needed = False
        return False
    from ..models import Sale, SalesOrder
    with session_scope() as db:
        used = any(db.execute(select(func.count()).select_from(m)).scalar() for m in (Sale, SalesOrder))
    _needed = not used
    return _needed


def _page(request: Request, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, "setup.html", {"error": "", "step": "choose", **ctx})


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    if not setup_needed():
        return RedirectResponse("/login", status_code=303)
    return _page(request)


@router.get("/setup/main")
@router.get("/setup/shop")
def setup_reopened():
    """These addresses stay in the address bar after the buttons are pressed; reloading starts over."""
    return RedirectResponse("/setup", status_code=303)


@router.post("/setup/main")
def setup_main(request: Request):
    global _needed
    if not setup_needed():
        return RedirectResponse("/login", status_code=303)
    from ..services import company
    company.write_config({"node": {"role": "main"}})
    config.load_config(force=True)
    _needed = False
    return RedirectResponse("/login", status_code=303)


def _main_address(raw: str) -> str:
    a = (raw or "").strip().rstrip("/")
    if not a:
        return ""
    if "://" not in a:
        a = "http://" + a
    scheme, rest = a.split("://", 1)
    host = rest.split("/")[0]           # people also paste the address of a page, like .../login
    if ":" not in host and scheme.lower() != "https":       # https has its own port (Tailscale Serve)
        host += ":8001"
    return f"{scheme.lower()}://{host}"


@router.post("/setup/shop")
async def setup_shop(request: Request):
    if not setup_needed():
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    url = _main_address(str(form.get("address") or ""))
    code = str(form.get("code") or "").strip()
    keep = {"address": str(form.get("address") or ""), "code": code, "step": "shop"}
    if not url or not code:
        return _page(request, error="Type the main computer's address and the pairing code.", **keep)
    try:
        r = httpx.post(f"{url}/sync/pair", json={"code": code}, timeout=20)
        if r.status_code != 200:
            msg = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else ""
            return _page(request, error=msg or f"The main computer answered {r.status_code}.", **keep)
        info = r.json()
        target = config.DATA_DIR / "optiflow_shop.db"
        if os.environ.get("OPTIFLOW_DB"):
            target = config.db_path().with_name(config.db_path().name.replace("_hq", "_shop"))
        waiting = f"{target}.pending"
        with httpx.stream("GET", f"{url}/sync/snapshot", headers={"X-Shop-Token": info["token"]}, timeout=300) as s:
            s.raise_for_status()
            with open(waiting + ".part", "wb") as f:
                for chunk in s.iter_bytes():
                    f.write(chunk)
        os.replace(waiting + ".part", waiting)
    except httpx.HTTPError:
        return _page(request, error=f"Could not reach the main computer at {url}. Check that it is switched on, "
                                    "that Tailscale is running on both computers, and the address.", **keep)
    from ..services import company
    company.write_config({"mode": "shop", "node": {"role": "shop"},
                          "sync": {"central_url": url, "shop_id": info["shop_code"], "node": int(info["node"]),
                                   "token": info["token"], "interval_sec": 15}})
    _runtime_env_to_shop()
    _restart_soon()
    return _page(request, step="done", shop_name=info.get("shop_name", ""))


def _runtime_env_to_shop() -> None:
    """The Windows launcher keeps the mode in data/runtime-env.json too."""
    import json
    p = config.DATA_DIR / "runtime-env.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["mode"] = "shop"
            p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass


def _restart_soon() -> None:
    """Start again as a shop computer (only when started by the app's own launcher)."""
    if os.environ.get("OPTIFLOW_SUPERVISED"):
        # run_optiflow.supervise() starts this again at once; config.yaml now says "shop"
        def ask():
            time.sleep(1.5)
            os._exit(75)
        threading.Thread(target=ask, daemon=True).start()
        return
    argv = list(sys.argv)
    frozen = getattr(sys, "frozen", False)
    if not frozen and not (argv and argv[0].endswith("run_optiflow.py")):
        return                      # started some other way: the page asks to reopen it
    if "--mode" in argv:
        i = argv.index("--mode")
        argv[i + 1:i + 2] = ["shop"]
    if "--config" not in argv and os.environ.get("OPTIFLOW_CONFIG"):
        argv += ["--config", os.environ["OPTIFLOW_CONFIG"]]
    if "--no-browser" not in argv:
        argv.append("--no-browser")
    cmd = argv if frozen else [sys.executable] + argv
    # RESET: unpack afresh; this copy deletes its unpacked files as it closes
    env = dict(os.environ, OPTIFLOW_WAIT_PORT="1", OPTIFLOW_MODE="shop", PYINSTALLER_RESET_ENVIRONMENT="1")

    def go():
        time.sleep(1.5)
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(cmd, env=env, cwd=os.getcwd(), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os._exit(0)

    threading.Thread(target=go, daemon=True).start()
