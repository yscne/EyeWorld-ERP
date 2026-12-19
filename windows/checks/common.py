"""Shared by the checks that run on GitHub's Windows computer. They install, stop and
delete Silvan Eye World, so they refuse to run on anybody's own computer."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

if not (os.name == "nt" and os.environ.get("CI")):
    raise SystemExit("These checks replace the installed program and delete its data: they run on GitHub only.")

# GitHub starts this from PowerShell 7, whose module folders break Windows' own PowerShell.
# Setup started from the desktop does not have them either.
os.environ.pop("PSModulePath", None)

PORT = 8001
URL = f"http://127.0.0.1:{PORT}"
HOME = Path(os.environ["ProgramData"]) / "SilvanEyeWorld"
APP = Path(os.environ["ProgramFiles"]) / "SilvanEyeWorld"
OUT = Path(os.environ.get("CHECK_OUT", "check-output")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
ADMIN = {"username": "admin", "password": "OptiFlow#Admin1"}     # a new install's starting password


def _note(kind: str, text: str) -> None:
    print(f"::{kind}::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"), flush=True)


def ok(text: str) -> None:
    print("[OK]", text, flush=True)


def fail(text: str):
    _note("error", text[-3500:])
    raise SystemExit(1)


def check(condition, text: str, detail="") -> None:
    if not condition:
        fail(f"{text}\n{detail}")
    ok(text)


def until(text: str, probe, seconds: int = 120):
    end, last = time.time() + seconds, ""
    while time.time() < end:
        try:
            if got := probe():
                ok(text)
                return got
        except Exception as e:          # not there yet
            last = repr(e)
        time.sleep(0.5)
    fail(f"{text}: still not after {seconds} seconds. {last}")


def run(*cmd, expect: int | None = 0, timeout: int = 900) -> str:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace",
                       stdin=subprocess.DEVNULL, timeout=timeout)
    if expect is not None and r.returncode != expect:
        fail(f"{' '.join(map(str, cmd))[:300]} ended with {r.returncode}, not {expect}\n{r.stdout}\n{r.stderr}")
    return r.stdout.strip()


def ps(script: str, expect: int | None = 0) -> str:
    return run("powershell", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + script, expect=expect)


def setup(exe: Path, *more, expect: int = 0) -> None:
    log = OUT / f"setup-{time.strftime('%H%M%S')}.log"
    r = subprocess.run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}", *more], timeout=900)
    if r.returncode != expect:
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else "(no log)"
        fail(f"setup ended with {r.returncode}, not {expect}\n" +
             "\n".join(line for line in text.splitlines() if re.search("background|server|rror|xception|exit code", line))[-2500:])


def health(port: int = PORT) -> dict:
    return httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=5).json()


def signed_in(port: int = PORT) -> httpx.Client:
    c = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
    r = c.post("/login", data=ADMIN)
    if r.headers.get("location") != "/dashboard":
        fail(f"sign in on port {port}: {r.status_code} {r.headers.get('location')}")
    return c


def add_customer(c: httpx.Client, name: str) -> None:
    r = c.post("/customers/new", data={"name": name, "phone": "9000012345", "age": "30", "gender": "m", "place": "Kochi"})
    if r.status_code != 303:
        fail(f"save customer {name}: {r.status_code} {r.text[:300]}")


def has_customer(c: httpx.Client, name: str) -> bool:
    return name in c.get("/customers", params={"q": name}).text.split("<tbody", 1)[-1]


def visible_windows(program: str) -> list[str]:
    """Windows a person can see that belong to a program."""
    import ctypes
    from ctypes import wintypes
    out = run("tasklist", "/FI", f"IMAGENAME eq {program}", "/FO", "CSV", "/NH")
    pids = {int(p) for p in re.findall(r'^"[^"]+","(\d+)"', out, re.M)}
    if not pids:
        fail(f"{program} is not running")
    found: list[str] = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(200)
            user32.GetWindowTextW(hwnd, text, 200)
            found.append(text.value or "(no title)")
        return True

    user32.EnumWindows(each, 0)
    return found


def server_logs() -> None:
    for log in (HOME / "logs").glob("*.log"):
        (OUT / log.name).write_bytes(log.read_bytes())


def main(body) -> None:
    try:
        body()
        _note("notice", f"{Path(sys.argv[0]).name}: everything passed")
    except SystemExit:
        raise
    except BaseException:
        import traceback
        fail(traceback.format_exc())
    finally:
        server_logs()
