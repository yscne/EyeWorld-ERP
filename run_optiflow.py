"""Standalone entry point for OptiFlow.exe / OptiFlow.app (PyInstaller) and local CLI runs.

On Windows/CLI, keeps config.yaml and data/*.db next to OptiFlow.exe.
On macOS .app bundles, stores writable data/*.db and config.yaml under
~/Library/Application Support/OptiFlow so dragging OptiFlow.app into
/Applications or running from a read-only .dmg works seamlessly.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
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


def _writable_base() -> Path:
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


def _ensure_gui_stdio() -> None:
    """Redirect None stdout/stderr in Finder GUI launches so uvicorn logger never fails."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = Path.home() / "Library" / "Logs" / "OptiFlow" if sys.platform == "darwin" else _writable_base() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(log_dir / "optiflow.log", "a", encoding="utf-8", buffering=1)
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


def main() -> None:
    _ensure_gui_stdio()
    base = _writable_base()
    bundle = _bundle_root()
    _seed_config_files(base, bundle)

    ap = argparse.ArgumentParser(description="Silvan Eye World — OptiFlow ERP Server")
    ap.add_argument("--host", default=os.environ.get("OPTIFLOW_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("OPTIFLOW_PORT", "8001")))
    ap.add_argument("--mode", choices=["hq", "shop"], default=os.environ.get("OPTIFLOW_MODE"))
    ap.add_argument("--config", default=os.environ.get("OPTIFLOW_CONFIG"))
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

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
