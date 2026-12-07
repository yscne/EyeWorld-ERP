"""Desktop web-app launcher for Silvan Eye World (OptiFlow).

Ensures the local OptiFlow server is running (starting it silently in the
background if needed), waits for /healthz, and opens the UI as a standalone
Edge/Chrome --app window.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import time
import urllib.request
import webbrowser
import winreg
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_runtime_cfg() -> tuple[str, int, str]:
    mode = "hq"
    port = 8001
    cfg = str(HERE / "data" / "config.yaml")
    env_file = HERE / "data" / "runtime-env.json"
    if env_file.exists():
        try:
            data = json.loads(env_file.read_text(encoding="utf-8"))
            mode = data.get("mode") or mode
            port = int(data.get("port") or port)
            cfg = data.get("config") or cfg
        except Exception:
            pass
    return mode, port, cfg


def _is_healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/healthz", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _start_server(mode: str, port: int, cfg: str) -> None:
    pythonw = HERE / "runtime" / "pythonw.exe"
    run_py = HERE / "run_optiflow.py"
    flags = (
        subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.CREATE_NO_WINDOW
    )
    if pythonw.exists() and run_py.exists():
        cmd = [
            str(pythonw),
            str(run_py),
            "--no-browser",
            "--mode",
            mode,
            "--port",
            str(port),
            "--config",
            cfg,
        ]
        subprocess.Popen(
            cmd,
            cwd=str(HERE),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        return

    bat = HERE / "start-optiflow.bat"
    if bat.exists():
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat)],
            cwd=str(HERE),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )


def _find_browser() -> str | None:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    lad = os.environ.get("LocalAppData", "")
    candidates = [
        Path(pf86) / "Microsoft/Edge/Application/msedge.exe",
        Path(pf) / "Microsoft/Edge/Application/msedge.exe",
        Path(lad) / "Microsoft/Edge/Application/msedge.exe",
        Path(pf) / "Google/Chrome/Application/chrome.exe",
        Path(pf86) / "Google/Chrome/Application/chrome.exe",
        Path(lad) / "Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if path and path.is_file():
            return str(path)

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for exe in ("msedge.exe", "chrome.exe"):
            sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
            try:
                with winreg.OpenKey(root, sub) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    if val and Path(val).is_file():
                        return val
            except OSError:
                pass

    return shutil.which("msedge") or shutil.which("chrome")


def _show_error(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(0, message, "Silvan Eye World", 0x10)


def main() -> None:
    mode, port, cfg = _load_runtime_cfg()
    url = f"http://127.0.0.1:{port}"

    if not _is_healthy(url):
        _start_server(mode, port, cfg)
        for _ in range(100):
            if _is_healthy(url):
                break
            time.sleep(0.25)
        else:
            _show_error(
                f"OptiFlow did not respond at {url}/healthz.\n"
                f"Check {HERE / 'logs' / 'optiflow.log'} for details."
            )
            return

    browser = _find_browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}"])
    else:
        webbrowser.open(url)


if __name__ == "__main__":
    main()
