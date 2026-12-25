"""The app window, used the way a person does: tabs, right-click, new window, printing frame tags.

    python windows/checks/check_app.py <setup.exe>

Mouse and keyboard are real; what the pages show is read over the browser engine's
debugging port, which only this check turns on.
"""
import base64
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
import zlib
from pathlib import Path

import httpx
import pypdfium2
import websocket
from PIL import Image, ImageChops, ImageFilter, ImageGrab
from pywinauto import Desktop, keyboard, mouse

from common import ADMIN, APP, HOME, OUT, URL, check, health, main, ok, ps, setup, signed_in, until, visible_windows, _note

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


# ------------------------------------------------------------ frame tags
TAGS = "Tag label printer"          # a name the app takes for a label printer
OTHERS = {"Office text": "Generic / Text Only", "Office colour": "MS Publisher Color Printer", "Office laser": "Microsoft PCL6 Class Driver"}


def add_printer(name: str, driver: str) -> Path | None:
    """A printer with one of Windows' own drivers that writes into a file instead of asking for a name."""
    file = OUT / f"{name}.pdf"
    ps(f"Add-PrinterDriver -Name '{driver}' -ErrorAction SilentlyContinue; Add-PrinterPort -Name '{file}'; "
       f"Add-Printer -Name '{name}' -DriverName '{driver}' -PortName '{file}'", expect=None)
    return file if ps(f"(Get-Printer -Name '{name}' -ErrorAction SilentlyContinue).Name", expect=None) == name else None


class Paper(ctypes.Structure):
    """A FORM_INFO_1: a paper size of one's own in Windows (thousandths of a mm)."""
    _fields_ = [("flags", ctypes.c_uint32), ("name", ctypes.c_wchar_p), ("wide", ctypes.c_int32), ("high", ctypes.c_int32),
                ("left", ctypes.c_int32), ("top", ctypes.c_int32), ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


def add_paper(name: str, wide: float, high: float) -> bool:
    """Drivers of label printers take any size; the one that prints into a PDF only takes sizes that Windows knows."""
    spool, printer = ctypes.WinDLL("winspool.drv"), ctypes.c_void_p()
    everything = (ctypes.c_void_p * 3)(None, None, 0x000F0003)          # PRINTER_DEFAULTS: to manage the printers
    w, h = round(wide * 1000), round(high * 1000)
    done = spool.OpenPrinterW(None, ctypes.byref(printer), everything) and spool.AddFormW(
        printer, 1, ctypes.byref(Paper(0, name, w, h, 0, 0, w, h)))
    spool.ClosePrinter(printer)
    return bool(done)


def queue(does: str) -> None:
    """Pause or Resume the label printer, as in Windows' own list of printers."""
    ps(f"Get-CimInstance Win32_Printer -Filter \"Name='{TAGS}'\" | Invoke-CimMethod -MethodName {does} | Out-Null")


def show_tab(title: str) -> None:
    """Bring a tab to the front, with nothing over it."""
    if popup():                 # the last real release is newer than a build that is only being checked
        press(popup(), "Later")
    w = window()
    next(i for i in w.descendants(control_type="ListItem") if i.parent().window_text() == "Tabs" and i.window_text().startswith(title)).click_input()
    time.sleep(1)


def says_box(tab: dict, part: str) -> str:
    return js(tab, f"document.querySelector('#tagPrinter [data-tp={part}]').textContent")


def choose(tab: dict, printer: str) -> str:
    """Pick a printer on the label page; what the page then says about it."""
    js(tab, f"""(() => {{ const s = document.querySelector('#tagPrinter [data-tp=printer]'); s.value = {json.dumps(printer)};
        s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()""")
    return until(f"the app describes {printer}", lambda: (s := says_box(tab, "state")) and "…" not in s and s, 60)


def picture(job: dict, n: int, right: float = 0, down: float = 0) -> Image.Image:
    """Tag n as the server drew it, black on white, moved by so many mm."""
    im = Image.frombytes("1", (job["wide"], job["high"]), zlib.decompress(base64.b64decode(job["tags"][n]["dots"]), -15))
    sheet = Image.new("L", im.size, 255)
    sheet.paste(0, (round(right * job["dpi"] / 25.4), round(down * job["dpi"] / 25.4)), im)
    return sheet


def printed(file: Path, dpi: int) -> list[tuple[tuple[float, float], Image.Image]]:
    """The pages of a PDF: their size in mm and a picture of each."""
    pdf = pypdfium2.PdfDocument(file.read_bytes())
    return [(tuple(round(n / 72 * 25.4, 1) for n in p.get_size()), p.render(scale=dpi / 72).to_pil().convert("L")) for p in pdf]


def same(page: Image.Image, sent: Image.Image) -> bool:
    """Whether the page shows the picture in its place, give or take two dots."""
    a, b = (Image.new("L", sent.size, 0) for _ in range(2))
    a.paste(page.point(lambda v: 255 if v < 128 else 0))
    b.paste(sent.point(lambda v: 255 if v < 128 else 0))
    return bool(b.getbbox()) and not any(ImageChops.subtract(x, y.filter(ImageFilter.MaxFilter(5))).getbbox() for x, y in ((a, b), (b, a)))


def frame_tags(tab: dict) -> None:
    """Tags have to land on their stickers: one page of the sticker's size for each, with the server's own dots."""
    c = signed_in()
    for name, price in (("Tag frame one", "2190"), ("Tag frame two", "12990")):
        c.post("/products", data={"name": name, "kind": "frame", "price": price, "cost": "100", "tax_rate": "0.05"})
    ps("Set-Service Spooler -StartupType Automatic; Start-Service Spooler")
    others = [name for name, driver in OTHERS.items() if add_printer(name, driver)]
    file = add_paper("Frame tag", 85, 11.8) and add_printer(TAGS, "Microsoft Print To PDF")
    check(file, "a printer that prints stickers into a PDF is there")

    js(tab, "location.href = '/inventory/labels?source=all'")
    tab = until("the label page opens", lambda: page("/inventory/labels"))
    until("it finds the app", lambda: js(tab, "document.getElementById('tagPrinter').dataset.where") == "app", 30)
    show_tab("Generate Barcode Labels")
    until("and picks the label printer by itself", lambda: js(tab, "document.querySelector('#tagPrinter [data-tp=printer]').value") == TAGS, 60)
    for name in others:
        why = "for text only" if "Text" in OTHERS[name] else "does not take 85 × 11.8 mm"
        check(why in (said := choose(tab, name)), f"{OTHERS[name]} is refused", said)
    state = choose(tab, TAGS)
    shot("label-printer")
    check(state.startswith("Ready for 85 × 11.8 mm"), "it is ready for the stickers", state)
    dpi = int(js(tab, "TagPrinter.dpi()"))

    js(tab, """(() => { const find = document.getElementById('lpSearch'); find.value = 'tag frame'; find.dispatchEvent(new Event('input'));
        document.getElementById('lpAll').click(); const n = document.querySelector('.lp-copies'); n.value = 2;
        n.dispatchEvent(new Event('change', {bubbles: true})); document.getElementById('lpPrint').click(); })()""")
    until("three tags are sent", lambda: says_box(tab, "message").startswith("Sent 3 tags"), 60)
    check(js(tab, """(() => { const r = document.querySelector('#tagPrinter [data-tp=message]').getBoundingClientRect();
        return r.height > 0 && r.top >= 0 && r.bottom <= innerHeight; })()"""), "and the page says so where it can be seen")
    shot("tags-sent")
    out = until("each on a page of its own", lambda: len(p := printed(file, dpi)) == 3 and p, 60)
    items = json.loads(js(tab, "JSON.stringify([...document.querySelectorAll('#lpTable tbody tr')].map(r => ({id: +r.dataset.id, copies: 1})))"))
    job = c.post("/inventory/labels/tags", data={"shop_id": js(tab, "document.querySelector('#lpOut [name=shop_id]').value"),
                                                 "items": json.dumps(items), "dpi": dpi}).json()
    for n, (size, im) in enumerate(out):
        im.save(OUT / f"tag-{n + 1}.png")
        check(abs(size[0] - 85) < 0.5 and abs(size[1] - 11.8) < 0.5, f"page {n + 1} is one sticker", size)
        check(same(im, picture(job, 0 if n < 2 else 1)), f"page {n + 1} shows its tag in the right place")

    file.unlink()
    js(tab, """(() => { for (const by of ['1,0', '1,0', '0,1']) document.querySelector(`[data-move="${by}"]`).click();
        document.querySelector('#tagPrinter [data-tp=test]').click(); })()""")
    out = until("a test sticker prints", lambda: len(p := printed(file, dpi)) == 1 and p, 60)
    out[0][1].save(OUT / "test-sticker.png")
    trial = c.get("/inventory/labels/trial", params={"dpi": dpi}).json()
    check(same(out[0][1], picture(trial, 0, right=1, down=0.5)), "moved by what the arrows say")

    file.unlink()
    queue("Pause")
    js(tab, "document.getElementById('lpPrint').click()")
    until("a paused printer is noticed", lambda: "nothing comes out yet" in says_box(tab, "message") and "paused" in says_box(tab, "message"), 60)
    shot("paused")
    js(tab, "document.querySelector('#tagPrinter .tp-stop').click()")
    until("Stop is heard", lambda: says_box(tab, "message").startswith("Stopped"), 30)
    until("and takes the tags back", lambda: ps(f"@(Get-PrintJob -PrinterName '{TAGS}').Count") == "0", 30)
    queue("Resume")
    js(tab, "location.reload()")
    until("the printer and the move are remembered", lambda: says_box(tab, "state").startswith("Ready")
          and says_box(tab, "moved") == "Moved 1 mm right, 0.5 mm down", 30)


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
    check(js(page("/help"), "window.SilvanApp.tags") == 1, "which can print tags too")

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

    frame_tags(page("/dashboard"))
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
