"""CRUD + list render helpers shared by routers."""
from __future__ import annotations

import json
from pathlib import Path

from datetime import datetime

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth
from .templates_ctx import nav_context

class _Identity:
    """Delegates attribute access to config so edits are reflected after
    restart; supports identity.name / identity.logo in templates."""

    def __getattr__(self, item):
        from . import config
        return config.app_identity().get(item)


def _product_img(sku: str, kind: str = "") -> str:
    """Static image for a product SKU; falls back to a kind-based image."""
    from . import config as _cfg
    base = _cfg.BUNDLE_DIR / "optiflow" / "static" / "img" / "product"
    for name in (f"{sku}.jpeg", f"{sku}.jpg", f"{sku}.png"):
        if (base / name).exists():
            return f"/static/img/product/{name}"
    by_kind = {"frame": "FRM-RB3025.jpeg", "lens": "LEN-BlueCut1.6.jpeg",
               "contact_lens": "CON-ACUV-OA.jpeg", "solution": "CON-ACUV-OA.jpeg",
               "accessory": "ACC-Case.jpeg", "service": "SVC-EyeTest.jpeg"}
    return f"/static/img/product/{by_kind.get(kind, 'ACC-Case.jpeg')}"


from . import config as _cfg_web
templates = Jinja2Templates(directory=str(_cfg_web.BUNDLE_DIR / "optiflow" / "templates"))


def _jinja_report_layout(audience, report_title=""):
    from .services import company as company_svc
    return company_svc.report_layout(audience, report_title)


def _jinja_company_profile():
    from .services import company as company_svc
    return company_svc.company()


templates.env.globals["optiflow_report_layout"] = _jinja_report_layout
templates.env.globals["optiflow_company_profile"] = _jinja_company_profile
templates.env.filters["vchtype"] = lambda s: {
    "sale": "Sales", "credit_note": "Credit Note", "grn": "Stock Journal",
    "purchase_invoice": "Purchase", "payment": "Payment", "receipt": "Receipt",
    "payroll": "Payroll", "depreciation": "Journal", "adjust": "Stock Journal",
}.get(s, (s or "Journal").replace("_", " ").title())
templates.env.globals["identity"] = _Identity()
templates.env.globals["bg"] = lambda: __import__("optiflow.config", fromlist=["config"]).bg_theme()
templates.env.globals["now"] = datetime.utcnow()

# pages only the main computer may change things on (read-only on a shop computer)
MAIN_PAGES = ("/head-office", "/users", "/products", "/shops", "/suppliers", "/coa", "/taxes", "/tax-settings",
              "/settings", "/access", "/franchise", "/sync/pair-code", "/password")


def _node_view(path: str = "") -> dict:
    from .services import node
    st = node.status()
    st["main_page"] = st["shop"] and any(path == p or path.startswith(p + "/") for p in MAIN_PAGES)
    if st["shop"]:
        from .db import session_scope
        from .services.sync_client import waiting
        with session_scope() as db:
            st["waiting"] = waiting(db)
    return st


templates.env.globals["node_view"] = _node_view
templates.env.globals["today"] = lambda: __import__("datetime").date.today()  # called each time, never stale
templates.env.globals["app_mode"] = lambda: __import__("optiflow.config", fromlist=["config"]).mode()
templates.env.globals["pimg"] = lambda sku, kind="": _product_img(sku, kind)
def parse_date(raw, default=None):
    """Parse a user-supplied date in dd/mm/yyyy (preferred) or YYYY-MM-DD."""
    s = (str(raw or "").strip())
    if not s:
        return default
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:10], fmt)
        except ValueError:
            continue
    return datetime.fromisoformat(s)


def _calc_age(birth_date, ref=None) -> str:
    if not birth_date:
        return "—"
    today = ref or datetime.utcnow()
    years = today.year - birth_date.year - (
        (today.month, today.day) < (birth_date.month, birth_date.day)
    )
    return f"{max(0, years)} yrs"


def _fmt_dmy(v) -> str:
    if not v:
        return "—"
    if hasattr(v, "strftime"):
        return v.strftime("%d/%m/%Y")
    s = str(v).strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
        except ValueError:
            pass
    return s


templates.env.filters["age"] = _calc_age
templates.env.filters["dmy"] = _fmt_dmy
templates.env.filters["dmy_hm"] = lambda v: v.strftime("%d/%m/%Y %H:%M") if hasattr(v, "strftime") else "—"
templates.env.filters["money"] = lambda v: f"{(v or 0):,.2f}"
from .services.common import eye_label as _eye_label  # noqa: E402
templates.env.filters["eye"] = _eye_label                 # od -> RE, os -> LE, ou -> BE
templates.env.filters["qty"] = lambda v: "" if v is None else f"{float(v):.2f}".rstrip("0").rstrip(".")  # 2.0 -> 2, 1.5 -> 1.5
templates.env.filters["inr"] = lambda v: __import__(
    "optiflow.services.india", fromlist=["india"]).money(v or 0)
templates.env.filters["inr_plain"] = lambda v: __import__(
    "optiflow.services.india", fromlist=["india"]).money(v or 0, with_symbol=False)


SHOP_COOKIE = "of_shop"


HO_NO_SALE = ("The head office warehouse buys, checks and sends stock; it does not sell. "
              "Take sales, orders, quotations and visits at a shop.")


def selling_shops(db, user) -> list:
    """Active shops this user may sell in; a shop-scoped user has only theirs.
    The head office warehouse never sells, so it is never one of them."""
    from sqlalchemy import select
    from .models import Shop
    stmt = select(Shop).where(Shop.active == True, Shop.is_head_office == False).order_by(Shop.id)  # noqa: E712
    from .services import node
    if node.is_shop():
        # a shop computer sells only for its own shop
        stmt = stmt.where(Shop.id == node.node_number())
    else:
        # a shop with its own computer sells there, not here (keeps bill numbers apart)
        stmt = stmt.where(Shop.own_computer == False)  # noqa: E712
    if user.shop_id:
        own = db.get(Shop, user.shop_id)
        if own is not None and own.is_head_office:
            raise HTTPException(403, HO_NO_SALE)
        stmt = stmt.where(Shop.id == user.shop_id)
    shops = list(db.execute(stmt).scalars())
    if not shops:
        if not node.is_shop() and user.shop_id and (own := db.get(Shop, user.shop_id)) is not None and own.own_computer:
            raise HTTPException(409, f"{own.name} has its own computer: sell there, so its bill numbers stay in one series.")
        raise HTTPException(409, "Your account has no active shop. Ask an administrator to check it.")
    return shops


def stock_shops(db, user) -> list:
    """Active places that hold stock, the head office warehouse included: for
    stock, purchasing, goods received, transfers and labels."""
    from sqlalchemy import select
    from .models import Shop
    stmt = select(Shop).where(Shop.active == True).order_by(Shop.is_head_office.desc(), Shop.id)  # noqa: E712
    from .services import node
    if node.is_shop():
        stmt = stmt.where(Shop.id == node.node_number())
    if user.shop_id:
        stmt = stmt.where(Shop.id == user.shop_id)
    shops = list(db.execute(stmt).scalars())
    if not shops:
        raise HTTPException(409, "Your account has no active shop. Ask an administrator to check it.")
    return shops


def current_shop_id(request: Request, shops: list) -> int:
    """The shop last picked on this computer, else the first one offered."""
    raw = request.cookies.get(SHOP_COOKIE, "")
    wanted = int(raw) if raw.isascii() and raw.isdigit() else 0
    ids = [s.id for s in shops]
    return wanted if wanted in ids else min(ids, default=1)


def shop_context(request: Request, db, user, form_id: str = "", stock: bool = False) -> dict:
    """What _shop_pick.html needs, plus every shop by id for naming the shop in lists.
    stock: the head office warehouse is offered too (it holds stock but never sells)."""
    from sqlalchemy import select
    from .models import Shop
    shops = stock_shops(db, user) if stock else selling_shops(db, user)
    return {"shops": shops, "shop_id": current_shop_id(request, shops), "shop_form": form_id,
            "all_shops": {s.id: s for s in db.execute(select(Shop).order_by(Shop.id)).scalars()}}


def may_use_shop(user, shop_id) -> bool:
    """False when the user is tied to one shop and this is not it."""
    return not user.shop_id or user.shop_id == shop_id


templates.env.globals["may_use_shop"] = may_use_shop


def _role_name(role) -> str:
    from .auth import ROLE_NAMES
    return ROLE_NAMES.get(role, str(role or "").replace("_", " ").title())


templates.env.filters["role_name"] = _role_name

PAY_METHOD_NAMES = {"cash": "Cash", "card": "Card", "wallet": "Digital wallet",
                    "upi": "UPI", "transfer": "Transfer", "bank": "Bank",
                    "credit": "On account", "mixed": "Split"}


def _pay_method(m) -> str:
    return PAY_METHOD_NAMES.get(m, str(m or "").replace("_", " ").title())


templates.env.filters["pay_method"] = _pay_method


def can_open(user, path: str) -> bool:
    """Whether a link to this screen would open for the user (role access)."""
    if user is None:
        return False
    from .services import access
    return user.role == "admin" or access.visible(user.role, path)


templates.env.globals["can_open"] = can_open

# the bottom menu on a phone: the few screens each role lives in. Everything
# else stays in the side menu. (path, label, icon)
PHONE_TABS: dict[str, list[tuple[str, str, str]]] = {
    "optometrist": [("/dashboard", "Home", "home"), ("/visits", "Visits", "visits"), ("/exams/new", "New test", "plus"),
                    ("/exams", "Tests", "list"), ("/customers", "Patients", "people")],
    "doctor": [("/exams?status=waiting", "Waiting", "visits"), ("/exams", "All tests", "list"),
               ("/customers", "Patients", "people")],
    "cashier": [("/dashboard", "Home", "home"), ("/visits", "Visits", "visits"), ("/pos", "Till", "till"),
                ("/orders", "Orders", "list"), ("/customers", "Patients", "people")],
}


def phone_tabs(request: Request, user) -> list[dict]:
    """Bottom menu for this role, with the screen being looked at marked."""
    from urllib.parse import urlsplit
    tabs = [{"path": p, "label": label, "icon": icon} for p, label, icon in PHONE_TABS.get(getattr(user, "role", ""), [])
            if can_open(user, urlsplit(p).path)]
    here = request.url.path
    def fits(tab):
        parts = urlsplit(tab["path"])
        if parts.query:
            return here == parts.path and parts.query in request.url.query
        return here == parts.path or here.startswith(parts.path + "/")
    on = max((t for t in tabs if fits(t)), key=lambda t: len(t["path"]), default=None)
    for t in tabs:
        t["on"] = t is on
    return tabs


templates.env.globals["phone_tabs"] = phone_tabs
templates.env.globals["home_for"] = lambda user: __import__("optiflow.auth", fromlist=["home_for"]).home_for(user)


def require_shop(user, shop_id) -> None:
    """Guard for acting on something that already belongs to a shop."""
    if not may_use_shop(user, shop_id):
        raise HTTPException(403, "This belongs to another shop. Your account can only make changes in its own shop.")


def posted_shop_id(request: Request, db, user, raw, stock: bool = False) -> int:
    """Shop a new document or record is being saved for. Never swaps a refused shop for
    another one: that would move the wrong shop's stock and cash. Selling records
    never go to the head office warehouse; stock records may (stock=True)."""
    shops = stock_shops(db, user) if stock else selling_shops(db, user)
    if raw in (None, "", 0, "0"):
        return current_shop_id(request, shops)
    if str(raw) not in {str(s.id) for s in shops}:
        from .models import Shop
        shop = db.get(Shop, int(raw)) if str(raw).isdigit() else None
        if shop is not None and shop.is_head_office and not stock:
            raise HTTPException(403, HO_NO_SALE)
        raise HTTPException(403, "Your account cannot use that shop. Reload the page and pick the shop again.")
    return int(raw)


async def bind(request: Request, model_cls, fields: list[str]) -> dict:
    """Bind submitted form data onto model fields with light coercion."""
    form = await request.form()
    out = {}
    cols = {c.name: c for c in model_cls.__table__.columns}
    for f in fields:
        raw = form.get(f)
        if raw is None or raw == "":
            continue
        col = cols.get(f)
        py = getattr(col.type, "python_type", str) if col is not None else str
        try:
            if py is bool:
                out[f] = raw in ("on", "true", "1", "True")
            elif py is int:
                out[f] = int(float(raw))
            elif py is float:
                out[f] = float(raw)
            else:
                out[f] = raw
        except (ValueError, TypeError):
            out[f] = raw
    return out


def parse_lines_json(raw, *, what: str = "line items") -> list:
    """Parse a JSON lines/cart field from a form submit into a list.

    Raises 400 with a friendly message instead of a 500 when the payload is
    missing, empty or malformed — browsers can submit the field blank when
    page JS fails to run."""
    import json as _json
    if raw is None or str(raw).strip() == "":
        raise HTTPException(400, f"No {what} were received — please reload the form and try again.")
    try:
        val = _json.loads(raw)
    except (ValueError, TypeError):
        raise HTTPException(400, f"The {what} data was unreadable — please reload the form and enter the lines again.")
    if not isinstance(val, list):
        raise HTTPException(400, f"The {what} data was unreadable — please reload the form and enter the lines again.")
    return val


def _top_shop_context(request: Request, user) -> dict:
    """Shops for the top-bar switcher: the same list and the same per-computer
    choice (of_shop cookie) that every in-page shop picker uses."""
    from .db import session_scope
    try:
        with session_scope("main") as db:
            shops = stock_shops(db, user)
            return {"top_shops": [{"id": s.id, "code": s.code, "name": s.name} for s in shops],
                    "top_shop_id": current_shop_id(request, shops)}
    except HTTPException:  # account with no active shop: no switcher
        return {"top_shops": [], "top_shop_id": 0}


def render(request: Request, template: str, ctx: dict, status_code: int = 200) -> HTMLResponse:
    user = ctx.get("user")
    base = open_nav(user)
    if user is not None and "top_shops" not in ctx:
        ctx.update(_top_shop_context(request, user))
    ctx.setdefault("nav_items", base["nav_items"])
    ctx.setdefault("sidebar", base["sidebar"])
    ctx.setdefault("sidebar_json", base["sidebar_json"])
    # Tally-style print provenance: every page can stamp who executed it and when.
    ctx.setdefault("printed_at", datetime.utcnow().strftime("%d/%m/%Y %H:%M:%S"))
    if user is not None:
        who = getattr(user, "full_name", "") or user.username
        ctx.setdefault("printed_by", f"{who} ({user.username}) · {user.role}")
    ctx.setdefault("active_nav", request.scope.get("route").path if request.scope.get("route") else "")
    from .templates_ctx import PAGE_HELP
    route_path = request.scope.get("route").path if request.scope.get("route") else ""
    ctx.setdefault("help_tip", PAGE_HELP.get(route_path, ""))
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


def open_nav(user) -> dict:
    """The menus for this user, without the screens the role may not open."""
    base = nav_context(user)
    if user is not None and user.role != "admin":
        from .services import access as _acc
        base["sidebar"] = _visible_sidebar(base["sidebar"], user.role, _acc)
        base["nav_items"] = [n for n in base["nav_items"]
                             if _acc.visible(user.role, n.get("path"))]
        base["sidebar_json"] = json.dumps(base["sidebar"])
    return base


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def _visible_sidebar(tree: list, role: str, acc) -> list:
    out = []
    for group in tree:
        if "subs" in group:
            subs = []
            for sub in group.get("subs", []):
                items = [it for it in sub.get("items", [])
                         if acc.visible(role, it.get("path"))]
                if items:
                    subs.append({**sub, "items": items})
            if subs:
                out.append({**group, "subs": subs})
        else:
            items = [it for it in group.get("items", [])
                     if acc.visible(role, it.get("path"))]
            if items:
                out.append({**group, "items": items})
    return out
