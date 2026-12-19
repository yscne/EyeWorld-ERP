"""Standalone entry point for OptiFlow.exe / OptiFlow.app (PyInstaller) and local CLI runs.

On Windows/CLI, keeps config.yaml and data/*.db next to OptiFlow.exe, or in the
folder given with --home (the Windows setup uses C:\\ProgramData\\SilvanEyeWorld).
On macOS .app bundles, stores writable data/*.db and config.yaml under
~/Library/Application Support/OptiFlow so dragging OptiFlow.app into
/Applications or running from a read-only .dmg works seamlessly.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn


def _is_macos_app() -> bool:
    return (
        sys.platform == "darwin"
        and getattr(sys, "frozen", False)
        and ".app/Contents/MacOS" in str(Path(sys.executable).resolve())
    )


RESTART = 75                    # exit code: start me again (a shop computer was just paired)
LOG_LIMIT = 10 << 20


def _home_option() -> str | None:
    """--home is needed before the other options are read: the log goes there too."""
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--home", default=os.environ.get("OPTIFLOW_HOME"))
    return ap.parse_known_args()[0].home


def _writable_base() -> Path:
    if home := _home_option():
        base = Path(home).resolve()
        base.mkdir(parents=True, exist_ok=True)
        return base
    if _is_macos_app():
        base = Path.home() / "Library" / "Application Support" / "OptiFlow"
        base.mkdir(parents=True, exist_ok=True)
        return base
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def _ensure_gui_stdio(name: str = "optiflow.log") -> None:
    """Redirect None stdout/stderr (Finder launches, Windows without a console) so uvicorn logger never fails."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = Path.home() / "Library" / "Logs" / "OptiFlow" if sys.platform == "darwin" else _writable_base() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / name
    try:
        if path.stat().st_size > LOG_LIMIT:
            os.replace(path, path.with_suffix(".old.log"))
    except OSError:
        pass                    # no log yet, or another copy has it open
    log_file = open(path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def _seed_config_files(base: Path, bundle: Path) -> None:
    for fname in ("config.yaml", "config-shop.yaml"):
        dst = base / fname
        src = bundle / fname
        if not dst.exists() and src.exists():
            shutil.copy2(src, dst)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _open_browser_when_ready(port: int) -> None:
    def _wait_and_open():
        url = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"{url}/healthz", timeout=1) as resp:
                    if resp.status == 200:
                        webbrowser.open(url)
                        return
            except Exception:
                time.sleep(0.25)

    threading.Thread(target=_wait_and_open, daemon=True).start()


def _stop_with_parent() -> None:
    """The server never outlives the process that looks after it, however that one ends."""
    parent = int(os.environ["OPTIFLOW_SUPERVISED"])

    def watch():
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.restype = wintypes.HANDLE
            k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            handle = k.OpenProcess(0x00100000, False, parent)       # SYNCHRONIZE
            if handle:
                k.WaitForSingleObject(handle, 0xFFFFFFFF)           # until it ends
        else:
            while os.getppid() == parent:
                time.sleep(0.5)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def supervise(args: list[str]) -> int:
    """Keep a server running: start it again at once when it asks, and after a crash."""
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve())]) + args
    env = dict(os.environ, OPTIFLOW_SUPERVISED=str(os.getpid()), PYINSTALLER_RESET_ENVIRONMENT="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    wait = 2
    while True:
        started = time.monotonic()
        code = subprocess.Popen(cmd, env=env, creationflags=flags, stdin=subprocess.DEVNULL).wait()
        if code == 0:
            return 0            # it stopped on purpose, or another copy already runs
        if code == RESTART:
            print("[OptiFlow] Restarting")
            continue
        wait = 2 if time.monotonic() - started > 60 else min(wait * 2, 60)
        print(f"[OptiFlow] The server stopped with code {code}; starting it again in {wait} seconds")
        time.sleep(wait)


def _maintenance(home: Path, old: str | None) -> int:
    """Steps the Windows setup runs. There is no console, so the outcome goes to a file setup reads."""
    from optiflow.services import carry_over
    code = 0
    try:
        if old:
            text = "Brought over: " + ", ".join(carry_over.carry_over(Path(old), home))
        else:
            made = carry_over.before_update(home)
            text = f"Backed up to {made}" if made else "No data to back up yet"
    except Exception as e:
        code, text = 1, str(e) or type(e).__name__
    (home / "logs").mkdir(parents=True, exist_ok=True)
    (home / "logs" / "setup-result.txt").write_text(text, encoding="utf-8")
    print(f"[OptiFlow] {text}")
    return code


def main() -> None:
    supervising = "--supervise" in sys.argv[1:]
    maintaining = any(a.split("=")[0] in ("--carry-over", "--before-update") for a in sys.argv[1:])
    # each process has its own log: on Windows an open one cannot be renamed
    _ensure_gui_stdio("starter.log" if supervising else "setup.log" if maintaining else "optiflow.log")
    base = _writable_base()
    if supervising:
        sys.exit(supervise([a for a in sys.argv[1:] if a != "--supervise"]))
    if os.environ.get("OPTIFLOW_SUPERVISED"):
        _stop_with_parent()

    ap = argparse.ArgumentParser(description="Silvan Eye World — OptiFlow ERP Server")
    ap.add_argument("--host", default=os.environ.get("OPTIFLOW_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("OPTIFLOW_PORT", "8001")))
    ap.add_argument("--mode", choices=["hq", "shop"], default=os.environ.get("OPTIFLOW_MODE"))
    ap.add_argument("--config", default=os.environ.get("OPTIFLOW_CONFIG"))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--home", help="folder for config.yaml, data and logs (default: next to the program)")
    ap.add_argument("--supervise", action="store_true", help="keep the server running, and start it again if it stops")
    ap.add_argument("--carry-over", metavar="FOLDER", help="copy the data of an earlier install to --home, then close")
    ap.add_argument("--before-update", action="store_true", help="back up the databases, then close")
    args = ap.parse_args()

    if args.carry_over or args.before_update:
        sys.exit(_maintenance(base, args.carry_over))
    _seed_config_files(base, _bundle_root())

    if os.environ.pop("OPTIFLOW_WAIT_PORT", "") == "1":
        # restarting itself (a new shop computer was just paired): wait for the old one to stop
        for _ in range(60):
            if not _port_open(args.port):
                break
            time.sleep(0.5)

    if _port_open(args.port):
        if not args.no_browser and os.environ.get("OPTIFLOW_NO_BROWSER") != "1":
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        print(f"[OptiFlow] Already running on http://127.0.0.1:{args.port}")
        return

    if args.mode:
        os.environ["OPTIFLOW_MODE"] = args.mode
    if args.config:
        os.environ["OPTIFLOW_CONFIG"] = str(Path(args.config).resolve())
    else:
        default_cfg = base / ("config-shop.yaml" if args.mode == "shop" else "config.yaml")
        if default_cfg.exists():
            os.environ["OPTIFLOW_CONFIG"] = str(default_cfg)

    os.environ.setdefault("OPTIFLOW_DATA_DIR", str(base / "data"))
    (base / "data").mkdir(parents=True, exist_ok=True)

    from optiflow.main import app

    print(f"[OptiFlow] Running in {os.environ.get('OPTIFLOW_MODE', 'config')} mode on http://{args.host}:{args.port}")
    print(f"[OptiFlow] Data directory: {os.environ['OPTIFLOW_DATA_DIR']}")
    if not args.no_browser and os.environ.get("OPTIFLOW_NO_BROWSER") != "1":
        _open_browser_when_ready(args.port)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
