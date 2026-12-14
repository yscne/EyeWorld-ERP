"""Run EyeWorld-ERP on a fresh demo DB and open 4 isolated browser windows side-by-side.

    python scripts/launch_4screens_live.py

Each window has its own browser profile, so all four stay signed in as different
people at once. Everything lives in a throwaway temp folder: the real data and
the repo's config.yaml are never touched. Stop it with Ctrl+C.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
TMP = tempfile.mkdtemp(prefix="eyeworld_4screens_")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

os.environ["OPTIFLOW_DATA_DIR"] = TMP
os.environ["OPTIFLOW_DB"] = os.path.join(TMP, "test_4screens.db")
os.environ["OPTIFLOW_NO_BACKUP"] = "1"
os.environ["OPTIFLOW_SEED"] = "demo"
os.environ.pop("OPTIFLOW_MODE", None)

# A config of its own, marked as the main computer, so the first-start screen
# does not appear and nothing done in the windows changes the repo's config.yaml.
_cfg = os.path.join(TMP, "config.yaml")
shutil.copy(os.path.join(REPO, "config.yaml"), _cfg)
with open(_cfg, "a", encoding="utf-8") as f:
    f.write("\nnode:\n  role: main\n")
os.environ["OPTIFLOW_CONFIG"] = _cfg

import uvicorn  # noqa: E402
from sqlalchemy import select  # noqa: E402

from optiflow import auth  # noqa: E402
from optiflow.db import session_scope  # noqa: E402
from optiflow.main import app  # noqa: E402
from optiflow.models import User  # noqa: E402

ACCOUNTS = [
    ("optometrist", "optometrist", 1, f"{BASE}/exams/new", "Optometrist"),
    ("doctor_test", "doctor", None, f"{BASE}/exams", "Doctor"),
    ("shopkeeper", "manager", 1, f"{BASE}/visits", "Shopkeeper"),
    ("head_office_test", "head_office", None, f"{BASE}/head-office", "Head Office"),
]


def ensure_users():
    with session_scope("main") as db:
        for username, role, shop_id, _, label in ACCOUNTS:
            u = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
            if not u:
                u = User(
                    username=username,
                    full_name=label,
                    role=role,
                    shop_id=shop_id,
                    password_hash=auth.hash_password("test1234"),
                    active=True,
                )
                db.add(u)
            else:
                u.role = role
                u.password_hash = auth.hash_password("test1234")
                u.shop_id = shop_id
                u.active = True
            if hasattr(u, "must_change_password"):
                u.must_change_password = False


CHROMIUM = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    shutil.which("google-chrome"),
    shutil.which("chromium"),
    shutil.which("msedge"),
]
FIREFOX = [
    "/Applications/Firefox.app/Contents/MacOS/firefox",
    "/Applications/Zen.app/Contents/MacOS/zen",
    "/Applications/Zen Browser.app/Contents/MacOS/zen",
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
    shutil.which("firefox"),
]


def find_browser():
    """(kind, path) of the first browser that can open separate profiles."""
    for kind, paths in (("chromium", CHROMIUM), ("firefox", FIREFOX)):
        for path in paths:
            if path and os.path.exists(path):
                return kind, path
    return None, None


def wait_for_server():
    for _ in range(80):
        try:
            urllib.request.urlopen(f"{BASE}/login", timeout=1)
            return True
        except Exception:
            time.sleep(0.25)
    return False


def open_four_windows():
    if not wait_for_server():
        print("Server did not start in time.")
        return
    ensure_users()
    kind, browser = find_browser()
    print("\n=== 4-Screen Live Test Logins (Password for all: test1234) ===")
    for username, _, _, url, label in ACCOUNTS:
        print(f"  {label:12s} | user: {username:16s} | {url}")
    print(f"  Throwaway data folder: {TMP}")
    print("==============================================================\n")

    if not browser:
        print("No Chrome, Edge or Firefox-type browser found. Open the 4 URLs above in separate browser profiles.")
        return

    W, H = 960, 520
    positions = [(0, 0), (W, 0), (0, H), (W, H)]
    for (username, _, _, url, _), (x, y) in zip(ACCOUNTS, positions):
        prof = os.path.join(TMP, f"profile_{username}")
        os.makedirs(prof, exist_ok=True)
        if kind == "chromium":
            cmd = [browser, f"--user-data-dir={prof}", f"--window-position={x},{y}",
                   f"--window-size={W},{H}", "--no-first-run", "--no-default-browser-check", url]
        else:
            # Firefox and Zen: a separate profile each; they cannot be placed, only sized
            cmd = [browser, "-profile", prof, "-no-remote", "-new-instance",
                   "-width", str(W), "-height", str(H), url]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)


if __name__ == "__main__":
    threading.Thread(target=open_four_windows, daemon=True).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
