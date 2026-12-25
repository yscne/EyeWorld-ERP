"""OptiFlow application factory and startup."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config
from .db import get_main_session, get_engine
from .models import Base
from .routers import (accounting_rt, assets_rt, backorders_rt, clinical_rt, customer_app_rt, head_office_rt,
                      crm_rt, dashboard, finance_rt, hr_rt,
                      inventory_rt, labels_rt, orders_rt, phase7_rt, phase8_rt, pos_rt, racks_rt,
                      purchasing_rt, reports_rt, returns_rt, settings_rt, shop_rt,
                      sync_api, sync_rt, tax_rt, visits_rt, users_rt, vouchers_rt)
from .routers import setup_rt
from .services import merge
from .services.sync_capture import register_sync_models
from .security import from_internet
from .web import templates


def _identity(request: Request) -> dict:
    return config.app_identity()


# Screen paths the access matrix can gate (sidebar leaves + top-bar items).
_KNOWN_SCREENS: set[str] = set()


def _load_known_screens() -> None:
    from .templates_ctx import SCREEN_LABELS
    _KNOWN_SCREENS.clear()
    _KNOWN_SCREENS.update(SCREEN_LABELS)


def create_app() -> FastAPI:
    app = FastAPI(title="OptiFlow", lifespan=None,
                  docs_url=None, redoc_url=None, openapi_url=None)

    # Serve under a URL prefix (e.g. /apps/optiflow/) when configured.
    # Strips the prefix from incoming paths and rewrites root-absolute
    # URLs in HTML responses and redirects. No-op when unset.
    base_path = os.environ.get("OPTIFLOW_BASE_PATH", "").rstrip("/")

    if base_path:
        from urllib.parse import quote

        class _BasePathMiddleware:
            def __init__(self, inner):
                self.inner = inner

            async def __call__(self, scope, receive, send):
                if scope["type"] not in ("http", "websocket"):
                    await self.inner(scope, receive, send)
                    return
                path = scope.get("path", "/")
                if path == base_path or path == base_path + "/":
                    scope["path"] = "/"
                    scope["of_base"] = base_path
                elif path.startswith(base_path + "/"):
                    scope["path"] = path[len(base_path):]
                    scope["of_base"] = base_path
                await self.inner(scope, receive, _RewriteSender(send))

        class _RewriteSender:
            """Buffers the response so the (rewritten) body length can be
            patched into the headers before anything reaches the server."""

            def __init__(self, send):
                self._send = send
                self._start = None
                self._chunks = []

            async def __call__(self, message):
                if message["type"] == "http.response.start":
                    headers = message.setdefault("headers", [])
                    for i, (k, v) in enumerate(headers):
                        if k.lower() == b"location" and v.startswith(b"/"):
                            headers[i] = (k, base_path.encode() + v)
                    self._start = message
                    return
                if message["type"] != "http.response.body":
                    await self._send(message)
                    return
                self._chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                body = b"".join(self._chunks)
                if b"<html" in body or b"<form" in body:
                    bp = base_path.encode()
                    new = body.replace(b'href="/', b'href="' + bp + b'/')
                    new = new.replace(b'src="/', b'src="' + bp + b'/')
                    new = new.replace(b"href='/", b"href='" + bp + b"/")
                    new = new.replace(b"src='/", b"src='" + bp + b"/")
                    new = new.replace(b'action="/', b'action="' + bp + b'/')
                    # tree widget data: paths are root-relative, prefix them too
                    if b'OFTree.init' in new and b'"path": "/' in new:
                        new = new.replace(b'"path": "/', b'"path": "' + bp + b'/')
                    # sidebar group titles link to their section hub; same
                    # JSON-embedded, JS-assigned treatment as "path" above
                    if b'"hub": "/' in new:
                        new = new.replace(b'"hub": "/', b'"hub": "' + bp + b'/')
                    # ag-grid row data carries root-absolute links that JS
                    # renders at runtime (invisible to attribute rewriting)
                    new = new.replace(b'link: "/', b'link: "' + bp + b'/')
                    body = new
                for i, (k, v) in enumerate(self._start["headers"]):
                    if k.lower() == b"content-length":
                        self._start["headers"][i] = (k, str(len(body)).encode())
                await self._send(self._start)
                await self._send({"type": "http.response.body", "body": body})

        app.add_middleware(_BasePathMiddleware)

    # --------------------------------------------------- security middleware
    # Security headers on every response; same-origin (CSRF) enforcement on
    # POSTs; coarse per-IP request throttling; role->screen enforcement from
    # the web-configurable access matrix. No CORS is configured on
    # purpose: the app is same-origin only, so cross-origin browser calls
    # are denied. All data access uses SQLAlchemy bound parameters (no
    # string-built SQL), so SQL injection is structurally mitigated.
    @app.middleware("http")
    async def first_start(request: Request, call_next):
        # a brand-new install asks first whether it is the main computer or a shop computer
        p = request.url.path
        if not p.startswith(("/setup", "/static", "/healthz", "/sync/")) and setup_rt.setup_needed():
            # 303: signing in from a page that was already open must open the question, not post to it
            return RedirectResponse("/setup", status_code=303)
        return await call_next(request)

    @app.middleware("http")
    async def harden(request: Request, call_next):
        from .security import SECURITY_HEADERS, origin_ok, client_ip, api_limiter, app_limiter
        # the customer app is the only part customers reach (routers/customer_app_rt.py)
        in_app = request.url.path == "/app" or request.url.path.startswith("/app/")
        if not in_app and from_internet(request):
            return HTMLResponse("<h1>404 Not Found</h1>", status_code=404)
        if in_app and request.headers.get("x-app-key"):
            from .db import get_main_session as _gms
            from .services.customer_app import from_host
            _db = next(_gms())
            try:
                if from_host(_db, request.headers["x-app-key"]):
                    request.scope["of_visitor"] = request.headers.get("x-real-ip", "").strip() or client_ip(request)
            finally:
                _db.close()
        if in_app and request.method == "POST":
            size = request.headers.get("content-length", "")
            if not size.isdigit() or int(size) > customer_app_rt.MAX_BODY:
                return JSONResponse({"detail": "That is too large to send. Use a smaller photo."}, status_code=413)
        if not origin_ok(request):
            return HTMLResponse("<h1>403 Forbidden</h1>", status_code=403)
        ip = client_ip(request)
        # a whole shop shares one address, so only pages and saves are counted
        if in_app:
            # many customers share one address on a mobile network; pictures are not counted
            if not request.url.path.startswith(("/app/static/", "/app/photo/")) and not app_limiter.allow(ip):
                return JSONResponse({"detail": "Too many requests. Wait a minute and try again."}, status_code=429)
        elif not request.url.path.startswith("/static/") and not api_limiter.allow(ip):
            return HTMLResponse("<h1>429 Too Many Requests</h1>", status_code=429)
        # ---- access matrix enforcement (page screens, non-admin roles)
        actor_tok = None
        once = None
        if not in_app and request.method in ("GET", "POST") and not request.url.path.startswith(
                # /sync/... is what the shop computers and the status bar call; the Sync page itself is checked
                ("/static", "/sync/", "/api", "/healthz")):
            from .db import get_main_session as _gms
            from . import auth as _auth
            from .services import access as _acc
            from .services.sync_capture import set_actor, reset_actor
            _db = next(_gms())
            try:
                _u = _auth.current_user(request, _db)
            finally:
                _db.close()
            if _u is not None:
                actor_tok = set_actor(_u.id, _u.username)
                if getattr(_u, "must_change_password", False):
                    p_norm = request.url.path.rstrip("/") or "/"
                    if p_norm not in ("/password", "/logout", "/login"):
                        reset_actor(actor_tok)
                        return RedirectResponse("/password", status_code=303)
                if _u.role != "admin":
                    p = request.url.path.rstrip("/") or "/"
                    matched = p if p in _KNOWN_SCREENS else max(
                        (kp for kp in _KNOWN_SCREENS if kp != "/" and p.startswith(kp + "/")),
                        key=len, default="",
                    )
                    target_path = matched or (p if _acc._perm_for_path(p) else "")
                    if request.method == "GET" and p in _acc.ROLE_DENIED.get(_u.role, ()):
                        # a screen this role's work leaves out: back to their own first screen
                        reset_actor(actor_tok)
                        return RedirectResponse(auth.home_for(_u), status_code=303)
                    if target_path and not _acc.allowed(_u.role, target_path):
                        reset_actor(actor_tok)
                        return _error_page(request, 403,
                                           "Your role does not have access to this screen. Ask an administrator "
                                           "to turn it on under Role Access Matrix.")
                    _acc.enter(_u.role, target_path)
                mark = request.query_params.get("_once", "")
                if request.method == "POST" and 0 < len(mark) <= 120:
                    from .services.once import saves
                    once = (_u.id, request.url.path, mark)
                    went = await saves.claim(once)
                    if went is not None:  # the same save again: its answer was lost on the way
                        reset_actor(actor_tok)
                        return RedirectResponse(went, status_code=303)
        went = None
        try:
            resp = await call_next(request)
            if resp.status_code in (302, 303):
                went = resp.headers.get("location")
        finally:
            if once is not None:
                from .services.once import saves
                saves.finish(once, went)
            if actor_tok is not None:
                from .services.sync_capture import reset_actor
                reset_actor(actor_tok)
        if request.url.path.startswith("/app/api/"):
            resp.headers["cache-control"] = "private, no-store"     # one customer's records, on a shared host
        for k, v in SECURITY_HEADERS:
            if k == b"permissions-policy" and request.url.path.endswith("/orders/new"):
                v = v.replace(b"camera=()", b"camera=(self)")  # barcode scanning
            resp.headers.append(k.decode(), v.decode())
        return resp

    # --------------------------------------------------- friendly error pages
    # Browser form submissions (PO / PI / sales order / delivery …) must show
    # a readable error page, never raw JSON. API paths keep JSON responses.
    def _wants_html(request: Request) -> bool:
        path = request.url.path
        if path.startswith(("/api", "/sync", "/app/")) or path == "/healthz":
            return False
        accept = request.headers.get("accept", "")
        return "text/html" in accept

    def _error_page(request: Request, status_code: int, message: str):
        titles = {400: "Request could not be processed",
                  403: "Not permitted",
                  404: "Not found",
                  409: "Action blocked"}
        # base.html needs the logged-in user for the sidebar; errors can
        # fire before/without auth, so resolve it best-effort
        user = None
        try:
            from .db import get_main_session as _gms
            from . import auth as _auth
            db = next(_gms())
            try:
                user = _auth.current_user(request, db)
            finally:
                db.close()
        except Exception:
            user = None
        if user is None:
            import html as _html
            t_esc = _html.escape(titles.get(status_code, "Something went wrong"))
            m_esc = _html.escape(str(message or ""))
            return HTMLResponse(
                f"<!doctype html><html><head><meta charset='utf-8'><title>{status_code} {t_esc}</title>"
                f"<style>body{{font-family:system-ui,sans-serif;max-width:520px;margin:80px auto;padding:24px;color:#111}}"
                f"a{{color:#1d4ed8}}</style></head><body><h1>{status_code} — {t_esc}</h1>"
                f"<p>{m_esc}</p><p><a href='/login'>Return to login</a></p></body></html>",
                status_code=status_code,
            )
        from .web import open_nav
        ctx = {"status_code": status_code,
               "title": titles.get(status_code, "Something went wrong"),
               "message": message, "user": user,
               "active_nav": "", "help_tip": "", "page_title": "Error",
               "printed_at": "", "printed_by": "",
               "nav_items": [], "sidebar": [], "sidebar_json": "[]"}
        try:
            base = open_nav(user)
            ctx.update(nav_items=base["nav_items"], sidebar=base["sidebar"],
                       sidebar_json=base["sidebar_json"])
        except Exception:
            pass
        return templates.TemplateResponse(request, "error.html", ctx,
                                          status_code=status_code)

    from starlette.exceptions import HTTPException as StarletteHTTPException
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(StarletteHTTPException)
    async def http_exception(request: Request, exc: StarletteHTTPException):
        detail = exc.detail if exc.detail else f"HTTP {exc.status_code}"
        more = {}
        if isinstance(detail, dict):
            more = {k: v for k, v in detail.items() if k != "detail"}
            detail = detail.get("detail") or str(detail)
        headers = dict(exc.headers) if exc.headers else None
        if _wants_html(request):
            # auth redirects (30x with Location) must stay redirects even in
            # browser navigations — only render the error card for 4xx/5xx
            if headers and exc.status_code in (301, 302, 303, 307, 308):
                return RedirectResponse(
                    headers["Location"] if "://" in headers["Location"] or
                    headers["Location"].startswith("/") else f"/{headers['Location']}",
                    status_code=exc.status_code, headers=headers)
            return _error_page(request, exc.status_code, str(detail))
        return JSONResponse({"detail": detail, **more}, status_code=exc.status_code,
                            headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception(request: Request, exc: RequestValidationError):
        if _wants_html(request):
            parts = []
            for err in exc.errors()[:3]:
                loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
                parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
            return _error_page(request, 400, "; ".join(parts) or "invalid input")
        if request.url.path.startswith("/app/"):    # shown to a customer
            return JSONResponse({"detail": "Something in that request was not right. Reload the app and try again."}, status_code=400)
        return JSONResponse({"detail": exc.errors()}, status_code=400)

    from .services.accounting import ShiftRequired

    @app.exception_handler(ShiftRequired)
    async def shift_required(request: Request, exc: ShiftRequired):
        if _wants_html(request):
            return _error_page(request, 409, str(exc))
        return JSONResponse({"detail": str(exc)}, status_code=409)

    from .services.node import MainOnly as _MainOnly

    @app.exception_handler(_MainOnly)
    async def main_only(request: Request, exc: _MainOnly):
        if _wants_html(request):
            return _error_page(request, 409, f"{exc} Open the main computer to do this.")
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception):
        import logging
        logging.getLogger("optiflow").exception("unhandled error on %s", request.url.path)
        if _wants_html(request):
            return _error_page(request, 500, "Unexpected server error — please try again.")
        return JSONResponse({"detail": "internal error"}, status_code=500)




    # ------------------------------------------------------------- startup
    Base.metadata.create_all(get_engine("main"))
    Base.metadata.create_all(get_engine("engines"))
    from .services import migrations
    migrations.run(get_engine("main"))
    register_sync_models()
    merge.MAPPER = dict(_syncable_models())
    _load_known_screens()

    # every save is recorded for the other computers; ids come from this computer's block
    from .services import replicate as _replicate
    _replicate.install()
    from .services import shop_scope as _shop_scope
    _shop_scope.install()
    # new shops and products get their barcode numbers (head office numbers the catalog)
    if not config.is_shop():
        from .services import barcodes as _barcodes
        _barcodes.install()

    from .seed import seed_if_empty
    if config.is_shop():
        with _replicate.local_upkeep():
            seed_if_empty()
    else:
        seed_if_empty()

    # the head office warehouse: holds stock, never sells
    if not config.is_shop():
        from .db import get_sessionmaker as _gsm
        from .services.stock_requests import ensure_head_office
        with _gsm("main")() as _db:
            if ensure_head_office(_db):
                _db.commit()
        # ledger accounts added since this database was made (franchise receivable)
        # shop numbers and item numbers for barcodes, once
        from .services.barcodes import backfill as _barcode_numbers
        with _gsm("main")() as _db:
            if _barcode_numbers(_db):
                _db.commit()
        from .services.supply import ensure_accounts
        with _gsm("main")() as _db:
            if ensure_accounts(_db):
                _db.commit()
        from .services.workflow import backfill as _stages
        with _gsm("main")() as _db:
            if _stages(_db):
                _db.commit()
        # the usual optical categories with their HSN codes and GST rates, once
        from .services.tax_categories import seed_defaults
        with _gsm("main")() as _db:
            if seed_defaults(_db):
                _db.commit()
        from .services.tax_categories import reading_glasses_power
        with _gsm("main")() as _db:
            if reading_glasses_power(_db):
                _db.commit()
        # shops, patients and prescriptions from before they had numbers
        try:
            from .services.numbering import backfill
            with _gsm("main")() as _db:
                if backfill(_db):
                    _db.commit()
        except Exception:
            import logging as _logging
            _logging.getLogger("optiflow").exception("could not number earlier patients")
        # till sales made before POS sales had their own sales order
        try:
            from .services.orders import backfill_pos_orders
            with _gsm("main")() as _db:
                if backfill_pos_orders(_db):
                    _db.commit()
        except Exception:
            import logging as _logging
            _logging.getLogger("optiflow").exception("could not add orders for earlier POS sales")

    # a shop computer swaps changes with the main computer every few seconds
    if config.is_shop():
        from .services import sync_client as _sc
        _sc.start_loop()
    # a copy of the database every day, kept two weeks
    from .services import backups as _backups
    _backups.start()

    from .services import training_doc
    training_doc.init(Path(__file__).parent / "templates")

    app.mount("/static", StaticFiles(directory=str(config.BUNDLE_DIR / "optiflow" / "static")), name="static")

    # ------------------------------------------------------------- routes
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, user=Depends(auth.current_user)):
        if not user:
            return RedirectResponse("/login", status_code=307)
        return RedirectResponse(auth.home_for(user), status_code=307)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return templates.TemplateResponse(request, "login.html", {"error": ""})

    @app.post("/login")
    async def login_submit(request: Request, db=Depends(get_main_session)):
        from .security import login_limiter, client_ip
        form = await request.form()
        username = str(form.get("username", "")).strip()
        ip = client_ip(request)
        gate = f"login:{ip}:{username}"
        locked = login_limiter.locked(gate)
        if locked:
            return templates.TemplateResponse(
                request, "login.html",
                {"error": f"Too many failed attempts — try again in {locked // 60 + 1} min"})
        if not login_limiter.allow(gate):
            return templates.TemplateResponse(
                request, "login.html",
                {"error": "Too many attempts — slow down and try again"})
        user = auth.login(db, username, form.get("password", ""))
        if not user:
            login_limiter.fail(gate)
            return templates.TemplateResponse(request, "login.html", {"error": "Invalid credentials"})
        login_limiter.reset(gate)
        token = auth.store.create(user)
        # first login (or after an admin reset): pick a new password first
        dest = "/password" if user.must_change_password else auth.home_for(user)
        resp = RedirectResponse(dest, status_code=303)
        is_https = (
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
            or request.url.scheme == "https"
        )
        resp.set_cookie(auth.SESSION_COOKIE, token, httponly=True, samesite="lax",
                        secure=is_https, max_age=int(auth.SESSION_TTL.total_seconds()),
                        path="/")
        return resp

    @app.post("/logout")
    def logout(request: Request):
        auth.store.drop(request.cookies.get(auth.SESSION_COOKIE))
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(auth.SESSION_COOKIE)
        return resp

    @app.get("/healthz")
    def healthz(request: Request):
        from . import __version__
        out = {"ok": True, "mode": config.mode(), "version": __version__, "app": config.app_identity()}
        # the Windows app on this computer opens links to the main computer as tabs of its own
        if config.is_shop() and request.client and request.client.host in ("127.0.0.1", "::1"):
            from .services import node
            out["main_url"] = node.main_url()
        return out

    @app.get("/favicon.ico")
    def favicon():
        from fastapi.responses import FileResponse
        return FileResponse(str(config.BUNDLE_DIR / "optiflow" / "static" / "silvan-logo.ico"))

    for rt in (dashboard.router, pos_rt.router, inventory_rt.router, labels_rt.router, racks_rt.router,
               purchasing_rt.router, orders_rt.router, crm_rt.router,
               clinical_rt.router, accounting_rt.router, finance_rt.router,
               vouchers_rt.router, backorders_rt.router, head_office_rt.router, returns_rt.router, visits_rt.router,
               assets_rt.router, hr_rt.router, reports_rt.router,
               phase7_rt.router, phase8_rt.router, sync_api.router,
               sync_rt.router, setup_rt.router, users_rt.router, shop_rt.router,
               settings_rt.router, tax_rt.router, customer_app_rt.router):
        app.include_router(rt)

    return app


def _syncable_models():
    from .models import Base as B
    skip = {"change_log", "sync_state", "merge_log", "user_sessions"}
    out = []
    for mapper in B.registry.mappers:
        cls = mapper.class_
        if cls.__tablename__ in skip:
            continue
        out.append((cls.__tablename__, cls))
    return out


app = create_app()
