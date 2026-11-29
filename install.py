#!/usr/bin/env python3
r"""
OptiFlow — one-click installer (Windows / Linux / macOS).

What it does
------------
 1. Resolves a Python 3.10+ runtime, in this order:
      a) runtime\python.exe  (Windows)  or  runtime/bin/python3 (Linux) — bundled
      b) an embeddable-python zip you dropped in (runtime\python-3*.zip)
      c) ONLINE download of the official embeddable zip (Windows only, if online)
      d) your system Python (>= 3.10)  -> venv at runtime\venv
 2. Installs every dependency OFFLINE from the bundled wheels\ folder
    (wheels\win for Windows, wheels\linux for x86_64 Linux).
 3. Any wheel missing from the bundle is downloaded from PyPI — but only
    when the machine is online. Fully offline installs work when the
    bundle matches your platform.
 4. Writes config.yaml for your chosen mode (HQ central node / Shop node),
    prepares the data folder and the start/stop scripts, then verifies
    the app boots and answers on http://127.0.0.1:<port>/healthz.

Usage
-----
    python install.py                     # interactive
    python install.py --mode hq  --port 8001
    python install.py --mode shop --port 8002 --central-url http://hq-host:8001
    python install.py --offline           # never touch the network

Then:
    start-optiflow.bat (Windows)   |   ./start-optiflow.sh (Linux)
    login: admin / OptiFlow#Admin1 ->  you are forced to change it
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = "OptiFlow"
PY_MIN = (3, 10)
EMBED_VER = "3.12.10"
EMBED_URL = f"https://www.python.org/ftp/python/{EMBED_VER}/python-{EMBED_VER}-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"

if os.name != "nt":
    HQ = "\033[1;36m"
    END = "\033[0m"
else:
    HQ = END = ""


def say(msg: str = "") -> None:
    print(f"{HQ}{msg}{END}", flush=True)


def warn(msg: str) -> None:
    print(f"  ! {msg}", flush=True)


def ok(msg: str) -> None:
    print(f"  + {msg}", flush=True)


def die(msg: str) -> None:
    warn(str(msg))
    print("\nInstallation did not complete. Fix the issue above and re-run install.py.",
          flush=True)
    sys.exit(1)


def is_online(timeout: float = 4.0) -> bool:
    for host, port in (("pypi.org", 443), ("www.python.org", 443), ("8.8.8.8", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def fetch(url: str, dest: Path, timeout: float = 120.0) -> bool:
    try:
        say(f"    downloading {url}")
        with urllib.request.urlopen(url, timeout=timeout) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        return dest.stat().st_size > 0
    except Exception as e:  # noqa: BLE001 — report any network failure
        warn(f"    download failed: {e}")
        return False


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(cmd, **kw)


# ----------------------------------------------------------------- runtime
def py_ver(exe: str) -> tuple[int, int] | None:
    try:
        out = run([exe, "-c", "import sys;print('%d %d' % sys.version_info[:2])"])
        a, b = out.stdout.strip().split()
        return int(a), int(b)
    except Exception:
        return None


def unpack_embeddable(zpath: Path, rt: Path) -> bool:
    """Extract an embeddable zip; enable pip/site discovery via ._pth edit."""
    try:
        work = rt / "_unpack"
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(work)
        src = work
        if not (work / "python.exe").exists():
            subs = [d for d in work.iterdir() if d.is_dir()]
            if len(subs) == 1:
                src = subs[0]
        rt.mkdir(parents=True, exist_ok=True)
        for item in src.iterdir():
            shutil.move(str(item), str(rt / item.name))
        shutil.rmtree(work, ignore_errors=True)
        for pth in rt.glob("python3*._pth"):
            body = pth.read_text()
            if "import site" not in body:
                extra = ".\nLib\\site-packages\n" if os.name == "nt" else ""
                pth.write_text(body.rstrip("\n") + "\nimport site\n" + extra)
        return True
    except Exception as e:  # noqa: BLE001
        warn(f"could not unpack {zpath.name}: {e}")
        return False


def find_runtime(offline: bool) -> str | None:
    """Return a python executable to drive the installation with."""
    rt = HERE / "runtime"

    # a) already-unpacked bundled runtime
    natives = [rt / "python.exe"] if os.name == "nt" else [rt / "bin" / "python3"]
    for cand in natives:
        if cand.exists() and py_ver(str(cand)):
            ok(f"using bundled runtime: {cand.relative_to(HERE)}")
            return str(cand)

    # b) an embeddable zip dropped by the operator
    zips = sorted(HERE.glob("python-3*.zip")) + sorted(rt.glob("python-3*.zip"))
    if zips:
        if unpack_embeddable(zips[0], rt):
            exe = natives[0]
            if exe.exists() and py_ver(str(exe)):
                ok(f"unpacked {zips[0].name} -> runtime/")
                return str(exe)

    # c) try to fetch the official embeddable runtime (Windows, online only)
    if os.name == "nt" and not offline:
        say(f"  attempting to fetch Python {EMBED_VER} embeddable runtime…")
        tmp = Path(tempfile.gettempdir()) / f"python-{EMBED_VER}-embed-amd64.zip"
        if fetch(EMBED_URL, tmp) and unpack_embeddable(tmp, rt):
            exe = rt / "python.exe"
            if exe.exists() and py_ver(str(exe)):
                ok("embeddable runtime installed from python.org")
                return str(exe)

    # d) system python -> venv
    cands = [sys.executable] if sys.executable else []
    cands += ["python3.12", "python3.11", "python3.10", "python3", "python"]
    seen: set[str] = set()
    for cand in cands:
        exe = shutil.which(cand) or (cand if os.path.isabs(cand) else "")
        if not exe or exe in seen:
            continue
        seen.add(exe)
        v = py_ver(exe)
        if v and v >= PY_MIN:
            say(f"  using system Python {v[0]}.{v[1]} -> creating venv at runtime/venv")
            venv = HERE / "runtime" / "venv"
            if run([exe, "-m", "venv", str(venv)]).returncode != 0:
                warn("could not create venv")
                continue
            exe = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python3"))
            ok(f"venv ready: {Path(exe).relative_to(HERE)}")
            return exe
        if v:
            warn(f"{cand} is Python {v[0]}.{v[1]} (need >= {PY_MIN[0]}.{PY_MIN[1]})")
    return None


def bootstrap_pip(py: str, offline: bool) -> None:
    """Ensure pip exists inside a runtime that lacks it (embeddable)."""
    if run([py, "-m", "pip", "--version"]).returncode == 0:
        return
    # offline path: install the pip wheel we ship, using pip itself off the wheel
    whls = sorted((HERE / "tools").glob("pip-*.whl")) or \
        sorted((HERE / "wheels").rglob("pip-*.whl"))
    if whls:
        target = Path(py).resolve().parent
        mod = target / "_pipmod"
        with zipfile.ZipFile(whls[0]) as z:
            z.extractall(mod)
        code = ("import sys;sys.path.insert(0,r'%s');"
                "from pip._internal.cli.main import main;sys.exit(main())" % mod)
        p = run([py, "-c", code, "install", "--no-index", str(whls[0])])
        shutil.rmtree(mod, ignore_errors=True)
        if p.returncode == 0:
            ok("pip bootstrapped from bundled wheel")
            return
    if offline:
        die("runtime has no pip and we are offline.\n"
            f"  Download {GET_PIP_URL} on another machine, save it next to "
            "install.py, then re-run.")
    tmp = Path(tempfile.gettempdir()) / "get-pip.py"
    if fetch(GET_PIP_URL, tmp) and \
            run([py, str(tmp), "--no-warn-script-location"]).returncode == 0:
        ok("pip bootstrapped from get-pip.py")
        return
    die("could not bootstrap pip in the bundled runtime")


# ----------------------------------------------------------------- wheels
def wheel_dir() -> Path:
    if os.name == "nt":
        return HERE / "wheels" / "win"
    mach = platform.machine().lower()
    if sys.platform.startswith("linux") and mach in ("x86_64", "amd64"):
        return HERE / "wheels" / "linux"
    return HERE / "wheels"  # best effort: pure wheels may still apply


def required_packages() -> list[str]:
    reqs = []
    for line in (HERE / "requirements.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            reqs.append(line)
    return reqs


def missing_wheels(wdir: Path) -> list[str]:
    """Requirement names that have no wheel file in the bundle."""
    have = {w.name.lower().replace("_", "-").split("-")[0] for w in wdir.glob("*.whl")} \
        if wdir.exists() else set()
    have |= {w.name.lower().replace("_", "-").split("-")[0]
             for w in (HERE / "wheels").glob("*.whl")}
    out = []
    for line in required_packages():
        name = re.split(r"[=<>!~\[ ]", line)[0].lower().replace("_", "-")
        if name not in have:
            out.append(name)
    return out


def install_deps(py: str, wdir: Path, offline: bool) -> None:
    say("  installing dependencies from bundled wheels (offline)…")
    base = [py, "-m", "pip", "install", "--no-index",
            "--find-links", str(wdir), "--find-links", str(HERE / "wheels")]
    p = run(base + ["-r", str(HERE / "requirements.txt")])
    if p.returncode == 0:
        ok("all dependencies installed offline")
        return

    tail = (p.stderr or p.stdout or "").strip().splitlines()
    warn("offline install incomplete:" + (f" {tail[-1]}" if tail else ""))

    gap = missing_wheels(wdir)
    if gap:
        say(f"  wheels missing from bundle: {', '.join(gap)}")
    if offline:
        die("offline mode: cannot fetch missing wheels.\n"
            "  Run again without --offline on a connected machine, or complete\n"
            "  the wheels/ folder on another machine and re-copy the package.")

    say("  trying to download missing packages (online gap-fill)…")
    p2 = run([py, "-m", "pip", "install",
              "--find-links", str(wdir), "--find-links", str(HERE / "wheels"),
              "-r", str(HERE / "requirements.txt")])
    if p2.returncode != 0:
        warn((p2.stderr or p2.stdout or "").strip()[-1200:])
        die("dependency installation failed")
    ok("dependencies installed (bundle + online gap-fill)")


# ----------------------------------------------------------------- config
def pick_mode(args) -> str:
    if args.mode:
        return args.mode
    say("")
    say("Which node is this machine?")
    say("   1) HQ  — central server (consolidates all shops)")
    say("   2) Shop — a branch node with its own local database")
    while True:
        choice = input("Choose 1 or 2 [1]: ").strip()
        if choice in ("", "1"):
            return "hq"
        if choice == "2":
            return "shop"
        say("   please type 1 or 2")


def write_config(mode: str, args) -> Path:
    src = HERE / ("config.yaml" if mode == "hq" else "config-shop.yaml")
    dst = HERE / "data" / "config.yaml"
    dst.parent.mkdir(parents=True, exist_ok=True)
    text = src.read_text()
    if mode == "shop" and args.central_url:
        text = re.sub(r"(?m)^(\s*)central_url\s*:.*$",
                      rf"\1central_url: {args.central_url}", text)
        if "central_url:" not in text:
            text += f"\ncentral_url: {args.central_url}\n"
    dst.write_text(text)
    ok(f"config written: data/config.yaml (mode={mode})")
    return dst


def free_port(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def write_launchers(port: int, mode: str = "hq") -> None:
    db_line_win = 'set "OPTIFLOW_DB=%~dp0data\\shop.db"\n' if mode == "shop" else ""
    db_line_sh = 'export OPTIFLOW_DB="$(pwd)/data/shop.db"\n' if mode == "shop" else ""
    if os.name == "nt":
        (HERE / "start-optiflow.bat").write_text(f"""@echo off
title {APP}
cd /d "%~dp0"
set "OPTIFLOW_CONFIG=%~dp0data\\config.yaml"
{db_line_win}set "PY="
if exist "runtime\\python.exe" set "PY=%~dp0runtime\\python.exe"
if not defined PY if exist "runtime\\venv\\Scripts\\python.exe" set "PY=%~dp0runtime\\venv\\Scripts\\python.exe"
if not defined PY set "PY=python"
echo Starting {APP} on http://127.0.0.1:{port}/  (close this window to stop)
"%PY%" -m uvicorn optiflow.main:app --host 0.0.0.0 --port {port}
""")
        (HERE / "stop-optiflow.bat").write_text("""@echo off
taskkill /fi "WINDOWTITLE eq OptiFlow*" /f >nul 2>&1
echo Stopped any OptiFlow window.
""")
    else:
        sh = HERE / "start-optiflow.sh"
        sh.write_text(f"""#!/usr/bin/env sh
cd "$(dirname "$0")"
export OPTIFLOW_CONFIG="$(pwd)/data/config.yaml"
{db_line_sh}PY=runtime/venv/bin/python
[ -x "$PY" ] || PY=runtime/bin/python3
[ -x "$PY" ] || PY=python3
echo "Starting {APP} on http://127.0.0.1:{port}/"
exec "$PY" -m uvicorn optiflow.main:app --host 0.0.0.0 --port {port}
""")
        sh.chmod(0o755)
    ok(f"start scripts written (port {port})")


# ----------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description=f"{APP} installer")
    ap.add_argument("--mode", choices=["hq", "shop"], help="node mode")
    ap.add_argument("--port", type=int, default=8001, help="server port (default 8001)")
    ap.add_argument("--central-url", default=None,
                    help="HQ base URL for shop nodes, e.g. http://hq-host:8001")
    ap.add_argument("--offline", action="store_true", help="never access the network")
    ap.add_argument("--no-start-check", action="store_true",
                    help="skip the boot verification")
    args = ap.parse_args()

    say("")
    say("=" * 62)
    say(f"  {APP} installer")
    say("=" * 62)

    if not free_port(args.port):
        die(f"port {args.port} is already in use — choose another with --port")

    say("")
    say("[1/5] Python runtime")
    py = find_runtime(args.offline)
    if not py:
        die("no usable Python runtime.\n"
            "  Windows: download the embeddable package\n"
            f"         {EMBED_URL}\n"
            "       and drop the zip next to install.py (or into runtime\\), then re-run.\n"
            "  Linux: install python3 (>= 3.10) and re-run.")
    if run([py, "-m", "pip", "--version"]).returncode != 0:
        say("  bootstrapping pip…")
        bootstrap_pip(py, args.offline)
    ok(f"runtime ready: {py}")

    say("")
    say("[2/5] Dependencies")
    install_deps(py, wheel_dir(), args.offline)

    say("")
    say("[3/5] Configuration")
    mode = pick_mode(args)
    cfg = write_config(mode, args)

    say("")
    say("[4/5] Data folder & launchers")
    db = HERE / "data" / ("optiflow_hq.db" if mode == "hq" else "shop.db")
    (HERE / "data").mkdir(exist_ok=True)
    write_launchers(args.port, mode)
    (HERE / "data" / "runtime-env.json").write_text(json.dumps({
        "mode": mode, "port": args.port, "db": str(db), "config": str(cfg),
        "python": py, "central_url": args.central_url or "",
    }, indent=2))
    ok(f"database will live at {db.relative_to(HERE)}")

    say("")
    say("[5/5] Boot verification")
    if not args.no_start_check:
        env = os.environ.copy()
        env["OPTIFLOW_DB"] = str(db)
        env["OPTIFLOW_CONFIG"] = str(cfg)
        env["OPTIFLOW_BASE_PATH"] = ""
        proc = None
        try:
            proc = subprocess.Popen(
                [py, "-m", "uvicorn", "optiflow.main:app", "--host", "127.0.0.1",
                 "--port", str(args.port)],
                cwd=str(HERE), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            import time
            up = False
            for _ in range(45):
                time.sleep(1)
                try:
                    with urllib.request.urlopen(
                            f"http://127.0.0.1:{args.port}/healthz", timeout=2) as r:
                        if r.status == 200:
                            up = True
                            break
                except Exception:
                    if proc.poll() is not None:
                        break
            if up:
                ok(f"server boots and answers on http://127.0.0.1:{args.port}/healthz")
            else:
                warn("could not verify boot (the app may still start fine — "
                     "try the start script)")
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
        except Exception as e:  # noqa: BLE001
            warn(f"verification skipped: {e}")

    say("")
    say("=" * 62)
    say(f"  {APP} is installed.")
    say(f"    start:  {'start-optiflow.bat' if os.name == 'nt' else './start-optiflow.sh'}")
    say(f"    open:   http://127.0.0.1:{args.port}/")
    say("    login:  admin / OptiFlow#Admin1   (change it on first login)")
    if mode == "shop":
        say("    sync:   set the HQ URL in Sync Console (or re-run with --central-url)")
    say("=" * 62)
    if os.name == "nt":
        say("  tip: allow the app through the Windows firewall if shops must")
        say("  reach this server over your network.")


if __name__ == "__main__":
    main()
