"""The app window, used the way a person does: tabs, right-click, new window.

    python windows/checks/check_app.py <setup.exe>

Mouse and keyboard are real; what the pages show is read over the browser engine's
debugging port, which only this check turns on.
"""
import ctypes
import functools
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import websocket
from PIL import ImageGrab
from pywinauto import Desktop, keyboard, mouse

from common import ADMIN, APP, HOME, OUT, URL, check, health, main, ok, ps, setup, until, visible_windows, _note

SETUP = Path(sys.argv[1]).resolve()
DEBUG = 9222
_shots = 0


def shot(name: str) -> None:
    global _shots
    _shots += 1
    ImageGrab.grab().save(OUT / f"{_shots:02d}-{name}.png")


def pages() -> list[dict]:
    return [t for t in httpx.get(f"http://127.0.0.1:{DEBUG}/json/list", timeout=5).json() if t["type"] == "page"]


def page(path: str) -> dict | None:
    return next((t for t in pages() if t["url"].startswith(URL + path)), None)


def count(path: str) -> int:
    return sum(t["url"].startswith(URL + path) for t in pages())


def js(target: dict, code: str):
    ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=20, suppress_origin=True)
    try:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": code, "returnByValue": True, "userGesture": True, "awaitPromise": True}}))
        while (answer := json.loads(ws.recv())).get("id") != 1:
            pass
        if "exceptionDetails" in answer.get("result", {}):
            raise RuntimeError(answer["result"]["exceptionDetails"])
        return answer["result"]["result"].get("value")
    finally:
        ws.close()


def sign_in(target: dict) -> None:
    js(target, f"""(() => {{ const f = document.querySelector('form input[name=password]').form;
        f.querySelector('[name=username]').value = {json.dumps(ADMIN['username'])};
        f.querySelector('[name=password]').value = {json.dumps(ADMIN['password'])};
        f.requestSubmit(); return true; }})()""")


def windows() -> list:
    return [w for w in Desktop(backend="uia").windows() if w.window_text().find("Silvan Eye World") >= 0]


def window(second: bool = False):
    return next(w for w in windows() if ("(window 2)" in w.window_text()) == second)


def tabs(w) -> list[str]:
    return [i.window_text() for i in w.descendants(control_type="ListItem") if i.parent().window_text() == "Tabs"]


def press(w, name: str) -> None:
    next(b for b in w.descendants(control_type="Button") if b.window_text() == name).click_input()


def right_click(w, target: dict, selector: str) -> None:
    """With the real mouse, in the middle of an element on the page."""
    spot = js(target, f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); e.scrollIntoView({{block: 'center'}});
        const r = e.getBoundingClientRect(), d = devicePixelRatio;
        return [(r.left + r.width / 2) * d, (r.top + r.height / 2) * d]; }})()""")
    view = max((c for c in w.descendants() if c.class_name() == "Chrome_WidgetWin_1" or c.element_info.control_type == "Document"),
               key=lambda c: c.rectangle().width() * c.rectangle().height()).rectangle()
    mouse.right_click(coords=(int(view.left + spot[0]), int(view.top + spot[1])))
    time.sleep(1.5)


def first_item() -> None:
    keyboard.send_keys("{DOWN}{ENTER}")


def what_is_there() -> None:
    """After a failure: what is on the screen, which programs run, and what Windows noted about a crash."""
    said = []
    for w in Desktop(backend="uia").windows():
        try:
            said.append(f"window {w.window_text()!r}: " + " | ".join(t.window_text() for t in w.descendants()[:60] if t.window_text())[:500])
        except Exception as e:
            said.append(repr(e))
    said.append(ps("Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'SilvanEyeWorld.exe','OptiFlow.exe' -or ($_.Name -eq "
                   "'msedgewebview2.exe' -and $_.CommandLine -notmatch '--type=') } | ForEach-Object { $_.Name + ' ' + $_.CommandLine } | Out-String -Width 900",
                   expect=None)[:1500])
    said.append(ps("Get-WinEvent -FilterHashtable @{LogName='Application'; Level=2; StartTime=(Get-Date).AddMinutes(-15)} -MaxEvents 4 | "
                   "ForEach-Object { $_.ProviderName + ': ' + $_.Message } | Out-String -Width 900", expect=None)[:1800])
    _note("warning", "\n".join(said)[:3800])


FEED = 8099
feed: dict[str, object] = {}        # address on the pretend GitHub -> what it answers


class Feed(http.server.BaseHTTPRequestHandler):
    answers = feed

    def do_GET(self):
        body = self.answers.get(self.path.split("?")[0], self.answers.get("*"))
        self.send_response(200 if body is not None else 404)
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "text/html" if body is self.answers.get("*") else "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def serve(port: int, answers: dict) -> http.server.ThreadingHTTPServer:
    s = http.server.ThreadingHTTPServer(("127.0.0.1", port), type("Answers", (Feed,), {"answers": answers}))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def release(digest: str) -> None:
    feed["/latest"] = {"tag_name": "v99.0.0", "assets": [
        {"name": "OptiFlow-Windows-v99.0.0.zip", "size": 1, "digest": "sha256:0", "browser_download_url": f"http://127.0.0.1:{FEED}/old.zip"},
        {"name": "SilvanEyeWorld-Setup-99.0.0.exe", "size": SETUP.stat().st_size, "digest": "sha256:" + digest,
         "browser_download_url": f"http://127.0.0.1:{FEED}/SilvanEyeWorld-Setup-99.0.0.exe"}]}


def popup():
    """An owned window may be listed under its owner."""
    for w in Desktop(backend="uia").windows():
        for x in [w, *(w.descendants(control_type="Window") if "Silvan Eye World" in w.window_text() else [])]:
            if x.window_text() == "New version available":
                return x
    return None


def says(words: str) -> bool:
    w = popup()
    return bool(w) and any(words in t.window_text() for t in w.descendants(control_type="Text"))


def app_pid() -> str:
    return ps("(Get-Process SilvanEyeWorld -ErrorAction SilentlyContinue).Id", expect=None)


def close_app() -> None:
    window().close()
    until("app closed", lambda: not app_pid())


def updates(start) -> None:
    ps(f"New-Item -Force 'HKLM:\\SOFTWARE\\SilvanEyeWorld' | Out-Null; Set-ItemProperty 'HKLM:\\SOFTWARE\\SilvanEyeWorld' UpdateFeed 'http://127.0.0.1:{FEED}/latest'")
    feed["/SilvanEyeWorld-Setup-99.0.0.exe"] = SETUP.read_bytes()
    serve(FEED, feed)
    backups = functools.partial(lambda: len(list(HOME.glob("data/backups/before-update/*"))))

    release("0" * 64)
    start()
    until("a newer release is offered", popup)
    front = ctypes.windll.user32.GetForegroundWindow()
    check(front != popup().handle, "without taking the keyboard from the page")
    shot("new-version")
    had, pid = backups(), app_pid()
    press(popup(), "Update")
    until("a download that is not the published file is refused", lambda: says("not the published one"))
    shot("refused")
    check(backups() == had and app_pid() == pid, "and nothing was installed")
    press(popup(), "Later")
    until("Later closes it", lambda: not popup())
    close_app()

    release(hashlib.sha256(SETUP.read_bytes()).hexdigest())
    start()
    until("it is offered again when the app opens", popup)
    pid = app_pid()
    ps("Remove-Item 'HKLM:\\SOFTWARE\\SilvanEyeWorld'")       # so that the new copy does not offer it once more
    press(popup(), "Update")
    time.sleep(3)
    shot("updating")
    until("Update installs it and opens the app again", lambda: (p := app_pid()) and p != pid and len(windows()) == 1, 240)
    check(backups() == had + 1, "the data was backed up first")
    until("the server answers", health)
    until("the app shows its page again", lambda: any(t["url"].startswith(URL) for t in pages()))
    time.sleep(2)
    shot("updated")
    close_app()


def shop_waits(start) -> None:
    """A pretend shop computer and main computer, to see in which order they are offered an update."""
    ps(f"New-Item -Force 'HKLM:\\SOFTWARE\\SilvanEyeWorld' | Out-Null; Set-ItemProperty 'HKLM:\\SOFTWARE\\SilvanEyeWorld' UpdateFeed 'http://127.0.0.1:{FEED}/latest'")
    ps("Stop-ScheduledTask -TaskName SilvanEyeWorld")
    until("server stopped", lambda: not ps("(Get-Process OptiFlow -ErrorAction SilentlyContinue).Id", expect=None))
    main_says = {"/healthz": {"ok": True, "mode": "hq", "version": "98.0.0"}}
    serve(8098, main_says)
    serve(8001, {"/healthz": {"ok": True, "mode": "shop", "main_url": "http://127.0.0.1:8098"}, "*": b"<title>Shop</title><h1>Shop</h1>"})
    start()
    until("the shop's app opens", lambda: len(windows()) == 1)
    time.sleep(30)          # it looks 15 seconds after opening
    check(not popup(), "a shop is not offered a version its main computer does not have yet")
    close_app()
    main_says["/healthz"]["version"] = "99.0.0"
    start()
    until("it is offered once the main computer has it", popup)
    close_app()


def body() -> None:
    setup(SETUP)
    until("server answers", health)
    httpx.post(URL + "/setup/main", timeout=60)

    # two ways to turn the debugging port on: the variable may be ignored for a program run as administrator
    env = dict(os.environ, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={DEBUG}")
    ps("$k = 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Edge\\WebView2\\AdditionalBrowserArguments'; New-Item -Force $k | Out-Null; "
       f"Set-ItemProperty $k -Name SilvanEyeWorld.exe -Value '--remote-debugging-port={DEBUG}'")
    exe = str(APP / "SilvanEyeWorld.exe")
    subprocess.Popen([exe], env=env)
    until("the app's window appears", lambda: windows(), 60)
    login = until("the app opens at the sign-in page", lambda: page("/login"))
    until("in a window of its own", lambda: len(windows()) == 1)
    shot("sign-in")
    sign_in(login)
    home = until("signing in opens the dashboard", lambda: page("/dashboard"))
    time.sleep(2)
    shot("dashboard")

    right_click(window(), home, "#nav-tree a[href$='/customers']")
    shot("right-click-link")
    first_item()
    customers = until("right-click, Open in new tab opens the link in a tab", lambda: page("/customers"))
    check(page("/dashboard"), "and the first tab stays where it was", [t["url"] for t in pages()])
    until("the window shows two tabs", lambda: len(tabs(window())) == 2, 20)
    names = until("each tab is named after its page", lambda: (n := tabs(window())) and len(set(n)) == 2 and n, 20)
    ok(f"tabs: {names}")
    shot("two-tabs")

    right_click(window(), customers, "form.pos-search button")
    shot("right-click-search")
    first_item()
    until("right-click on a search button opens its result in a tab", lambda: page("/customers?q="))

    asks = """(() => { const b = document.createElement('button'), f = document.createElement('form');
        f.method = 'post'; f.action = '/customers/new'; f.append(b); document.body.append(f);
        b.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true})); const to = window.__silvanButtonAddress(); f.remove(); return to; })()"""
    check(js(customers, asks) is None, "a button that saves something is not offered in a tab")

    before = len(pages())
    js(page("/dashboard"), "(() => { const a = document.createElement('a'); a.href = '/help'; a.target = '_blank'; "
                           "document.body.append(a); a.click(); a.remove(); })()")
    until("links made for a new page open a tab, not a window", lambda: page("/help") and len(pages()) == before + 1)
    check(len(windows()) == 1, "still one window")

    window().set_focus()
    keyboard.send_keys("^t")
    until("Ctrl+T opens a tab", lambda: len(tabs(window())) == 5, 30)
    time.sleep(2)
    keyboard.send_keys("^w")
    until("Ctrl+W closes it", lambda: len(tabs(window())) == 4, 30)

    press(window(), "New window")
    other = until("New window starts at the sign-in page", lambda: page("/login"))
    until("as a second window", lambda: len(windows()) == 2)
    shot("new-window")
    check(js(page("/dashboard"), "fetch('/dashboard').then(r => new URL(r.url).pathname)") == "/dashboard",
          "the first window is still signed in")
    sign_in(other)
    until("signing in works there too", lambda: count("/dashboard") == 2)
    window(second=True).close()
    until("it closes", lambda: len(windows()) == 1)
    press(window(), "New window")
    until("and the next new window is signed out again", lambda: page("/login"))
    window(second=True).close()
    until("it closes again", lambda: len(windows()) == 1)

    subprocess.run([exe], env=env, timeout=60)
    time.sleep(2)
    check(len(windows()) == 1, "opening the app again brings the same window forward")
    check(visible_windows("OptiFlow.exe") == [], "no terminal window", visible_windows("OptiFlow.exe"))

    ps("Stop-ScheduledTask -TaskName SilvanEyeWorld")
    until("server stopped", lambda: not ps("(Get-Process OptiFlow -ErrorAction SilentlyContinue).Id", expect=None))
    press(window(), "Reload")
    until("the window says it is starting", lambda: any("Starting Silvan" in t.window_text()
                                                         for t in window().descendants(control_type="Text")), 60)
    shot("waiting")
    ps("Start-ScheduledTask -TaskName SilvanEyeWorld")
    until("and carries on by itself when the server is back", lambda: health() and not any(
        "Starting Silvan" in t.window_text() for t in window().descendants(control_type="Text")))
    time.sleep(3)
    shot("back")

    window().close()
    until("closing the window closes the app", lambda: not ps("(Get-Process SilvanEyeWorld -ErrorAction SilentlyContinue).Id", expect=None))
    check(health()["ok"], "while the server keeps running for the shops")

    updates(lambda: subprocess.Popen([exe], env=env))
    shop_waits(lambda: subprocess.Popen([exe], env=env))


try:
    main(body)
except SystemExit:
    shot("failed")
    what_is_there()
    raise
