"""The customer app: what a customer can see and do from their own phone.

The app runs on the main computer only and works on the same records as the
staff: signing up makes a customer, an order is a sales order held against the
shop's stock, an eye test is an appointment. The next sync takes them to the
shop's own computer.

Phone numbers are not proved by SMS, so an account shows only what was done in
the app until the shop gives the customer a code (AppAccount.confirmed_at).
Prescriptions and purchases from the shop stay hidden until then.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import config
from ..models import (AppAccount, AppRxPhoto, AppSession, Appointment, Customer, Patient, Prescription,
                      Product, ProductPhoto, SalesOrder, SalesOrderLine, Shop, ShopNotice, SyncState)
from ..security import hash_password, verify_password
from . import customers as cust_svc
from . import discounts, notices, pricing, reservations, workflow
from . import orders as order_svc
from .india import state_for_place
from .numbering import next_in_series, shop_prefix
from .tax_categories import Lookup

SESSION_DAYS = 180
CODE_HOURS = 24
MIN_PASSWORD = 6
MOST_WAITING = 5          # orders a customer may have waiting for the shop: each one holds stock
MOST_BOOKINGS = 3
BOOK_DAYS = 14
MOST_QTY = 10
PAGE = 24
PURPOSES = {"exam": "Eye test", "fitting": "Contact lens fitting", "consult": "Advice on frames and lenses"}
SETTINGS_KEY = "customer_app"

# one customer action at a time: two phones must not get the same last frame or order number
_saving = threading.RLock()


class AppError(ValueError):
    """Something the customer can put right; the message is shown to them."""

    def __init__(self, message: str, field: str = ""):
        self.field = field
        super().__init__(message)


@contextmanager
def saving(db: Session):
    with _saving:
        try:
            yield
            db.commit()
        except Exception:
            db.rollback()
            raise


# ---------------------------------------------------------------- settings
def settings(db: Session) -> dict:
    row = db.get(SyncState, SETTINGS_KEY)
    try:
        saved = json.loads(row.value) if row else {}
    except ValueError:
        saved = {}
    return {"enabled": True, "name": "Silvan Eye Optics", "url": "", "hidden_shops": [], "host_key": "", **saved}


def save_settings(db: Session, **values) -> None:
    row = db.get(SyncState, SETTINGS_KEY)
    if row is None:
        row = SyncState(key=SETTINGS_KEY, value="{}")
        db.add(row)
    row.value = json.dumps({**settings(db), **values})


def from_host(db: Session, key: str) -> bool:
    """The request was passed on by the web app's own host (Vercel), which holds the key from the settings."""
    ours = settings(db)["host_key"]
    return bool(ours) and secrets.compare_digest(ours.encode(), key.encode())


def shops(db: Session) -> list[Shop]:
    """The shops customers can pick: never the head office warehouse."""
    hidden = set(settings(db)["hidden_shops"])
    return [s for s in db.execute(select(Shop).where(
        Shop.active == True, Shop.is_head_office == False).order_by(Shop.name)).scalars()  # noqa: E712
        if s.id not in hidden]


def shop_of(db: Session, raw) -> Shop:
    shop = next((s for s in shops(db) if str(s.id) == str(raw)), None)
    if shop is None:
        raise AppError("Choose a shop.", "shop_id")
    return shop


# ---------------------------------------------------------------- accounts
def clean_phone(raw) -> str:
    digits = cust_svc.digits_of(raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not 10 <= len(digits) <= 15:
        raise AppError("Enter a 10-digit phone number.", "phone")
    return digits


def _by_phone(db: Session, raw) -> AppAccount | None:
    return db.execute(select(AppAccount).where(AppAccount.phone_key == clean_phone(raw)[-10:])).scalars().first()


def _check_password(raw) -> str:
    raw = str(raw or "")
    if len(raw.strip()) < MIN_PASSWORD:
        raise AppError(f"Use at least {MIN_PASSWORD} characters for the password.", "password")
    if len(raw) > 200:
        raise AppError("That password is too long.", "password")
    return raw


def _details(data: dict) -> dict:
    """The details the ERP asks of every new customer, under the same rules."""
    name = " ".join(str(data.get("name") or "").split())[:120]
    if not name:
        raise AppError("Enter your name.", "name")
    gender, place = str(data.get("gender") or ""), " ".join(str(data.get("place") or "").split())[:80]
    if not gender or gender not in cust_svc.GENDERS:
        raise AppError("Choose your gender.", "gender")
    if not place:
        raise AppError("Enter your town or place.", "place")
    cust_svc.need_details(gender=gender, place=place)      # and anything the ERP asks for later
    born, raw = None, str(data.get("birth_date") or "").strip()
    if raw:
        try:
            born = datetime.strptime(raw[:10], "%Y-%m-%d")
        except ValueError:
            raise AppError("Enter the date of birth as a date.", "birth_date")
        if born > datetime.now() or born.year < 1900:
            raise AppError("Check the date of birth.", "birth_date")
    email = str(data.get("email") or "").strip()[:120]
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise AppError("Check the email address.", "email")
    return {"name": name, "gender": gender, "place": place, "birth_date": born, "email": email}


def sign_up(db: Session, data: dict) -> AppAccount:
    phone = clean_phone(data.get("phone"))
    who = _details(data)
    password = _check_password(data.get("password"))
    shop = shop_of(db, data.get("shop_id"))
    if _by_phone(db, phone):
        raise AppError("This phone number already has an account. Log in, or ask the shop for a code "
                       "if you forgot the password.", "phone")
    cust = cust_svc.find_by_phone(db, phone)
    new = cust is None
    if new:
        cust = cust_svc.quick_create(db, phone=phone, **who)
        cust.source, cust.shop_id = "online", shop.id
    acct = AppAccount(customer_id=cust.id, shop_id=shop.id, phone=phone, phone_key=phone[-10:],
                      password_hash=hash_password(password), new_customer=new, **who)
    db.add(acct)
    db.flush()
    return acct


def log_in(db: Session, phone, password) -> AppAccount:
    acct = _by_phone(db, phone)
    if acct is None or not verify_password(str(password or ""), acct.password_hash):
        raise AppError("The phone number or password is wrong.", "password")
    return acct


def make_code(db: Session, acct: AppAccount) -> str:
    """Staff: a code for the customer in front of them (or known on the phone)."""
    acct.code = f"{secrets.randbelow(10 ** 6):06d}"
    acct.code_until = datetime.utcnow() + timedelta(hours=CODE_HOURS)
    db.flush()
    return acct.code


def live_code(acct: AppAccount) -> str:
    return acct.code if acct.code and acct.code_until and acct.code_until > datetime.utcnow() else ""


def use_code(db: Session, acct: AppAccount | None, code) -> None:
    typed, want = cust_svc.digits_of(code), live_code(acct) if acct else ""
    if not want or not secrets.compare_digest(typed, want):
        raise AppError("That code is wrong or has run out. Ask the shop for a new one.", "code")
    acct.code, acct.code_until = "", None
    acct.confirmed_at = acct.confirmed_at or datetime.utcnow()


def reset_password(db: Session, phone, code, password) -> AppAccount:
    """Forgot the password, or somebody else signed up with this number: the
    code from the shop proves whose it is, and every other phone is signed out."""
    acct = _by_phone(db, phone)
    password = _check_password(password)
    use_code(db, acct, code)
    acct.password_hash = hash_password(password)
    sign_out_everywhere(db, acct)
    return acct


def update_details(db: Session, acct: AppAccount, data: dict) -> None:
    who = _details(data)
    for k, v in who.items():
        setattr(acct, k, v)
    if not (acct.confirmed_at or acct.new_customer):
        return          # not proved to be this customer: the shop's record stays as it is
    cust = db.get(Customer, acct.customer_id)
    cust.name, cust.place, cust.email, cust.birth_date = who["name"], who["place"], who["email"], who["birth_date"]
    cust.state = state_for_place(cust.place, cust.state)
    holder = cust_svc.holder_patient(db, cust)
    holder.name, holder.gender, holder.birth_date = who["name"], who["gender"], who["birth_date"]


def close(db: Session, acct: AppAccount, password) -> None:
    """The customer deletes their app account. Orders and the shop's own records stay."""
    if not verify_password(str(password or ""), acct.password_hash):
        raise AppError("The password is wrong.", "password")
    sign_out_everywhere(db, acct)
    acct.closed_at = datetime.utcnow()
    acct.phone_key, acct.password_hash, acct.code = f"closed:{acct.uuid}", "", ""
    acct.phone = acct.name = acct.gender = acct.place = acct.email = ""
    acct.birth_date = acct.confirmed_at = None


# ---------------------------------------------------------------- sign-ins
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(db: Session, acct: AppAccount) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AppSession(token_hash=_hash(token), account_id=acct.id))
    db.flush()
    return token


def account_for(db: Session, token: str | None) -> AppAccount | None:
    if not token:
        return None
    row = db.execute(select(AppSession).where(AppSession.token_hash == _hash(token))).scalars().first()
    if row is None or row.created_at < datetime.utcnow() - timedelta(days=SESSION_DAYS):
        return None
    acct = db.get(AppAccount, row.account_id)
    return acct if acct and not acct.closed_at else None


def sign_out(db: Session, token: str | None) -> None:
    for row in db.execute(select(AppSession).where(AppSession.token_hash == _hash(token or ""))).scalars():
        db.delete(row)


def sign_out_everywhere(db: Session, acct: AppAccount) -> None:
    for row in db.execute(select(AppSession).where(AppSession.account_id == acct.id)).scalars():
        db.delete(row)


def me(db: Session, acct: AppAccount) -> dict:
    out = {"name": acct.name, "phone": acct.phone, "gender": acct.gender, "place": acct.place, "email": acct.email,
           "birth_date": acct.birth_date.strftime("%Y-%m-%d") if acct.birth_date else "",
           "shop_id": acct.shop_id, "confirmed": bool(acct.confirmed_at)}
    if acct.confirmed_at:
        cust = db.get(Customer, acct.customer_id)
        out["points"] = int(cust.loyalty_points or 0) if cust else 0
    return out


# ---------------------------------------------------------------- catalogue
def photo_folder():
    p = config.DATA_DIR / "product_photos"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _photos(db: Session, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for pid, file in db.execute(select(ProductPhoto.product_id, ProductPhoto.file)
                                .where(ProductPhoto.product_id.in_(ids)).order_by(ProductPhoto.id)):
        out.setdefault(pid, []).append(file)
    return out


def _sellable(p: Product) -> bool:
    return bool(p.active and p.in_app and (p.price or 0) > 0 and p.kind not in ("lens", "service"))


def _stock(db: Session, shop_id: int) -> dict[int, float]:
    from .stock_requests import available_map
    return available_map(db, shop_id)


def _card(db: Session, p: Product, shop_id: int, look: Lookup, left: float, photos: list[str]) -> dict:
    cat, off = look.category(p), discounts.promo_off(db, p, shop_id)
    return {"id": p.id, "name": p.name, "brand": p.brand.name if p.brand else "", "model": p.model or "",
            "colour": p.colour or "", "size": p.size or "", "kind": p.kind, "category": cat.name if cat else "",
            "mrp": round(p.price, 2), "price": round(max(p.price - off, 0), 2), "photo": photos[0] if photos else "",
            "left": int(max(left, 0)), "lenses": p.kind == "frame" and not look.has_power(p),
            "power": p.kind == "contact_lens" and look.has_power(p)}


def catalogue(db: Session, shop: Shop, *, q: str = "", category: str = "", brand: str = "",
              sort: str = "", page: int = 1) -> dict:
    """What is on the shop's shelves right now and not promised to anyone."""
    look, stock = Lookup(db), _stock(db, shop.id)
    rows = [p for p in db.execute(select(Product).where(
        Product.active == True, Product.in_app == True, Product.price > 0,  # noqa: E712
        Product.kind.not_in(("lens", "service")))).scalars() if stock.get(p.id, 0) >= 1]
    cat_of = {p.id: look.category(p) for p in rows}
    cats = {c.name: c.sort for c in cat_of.values() if c}
    brands = sorted({p.brand.name for p in rows if p.brand}, key=str.lower)
    words = q.lower().split()[:8]
    rows = [p for p in rows
            if (not category or (cat_of[p.id] and cat_of[p.id].name == category))
            and (not brand or (p.brand and p.brand.name == brand))
            and all(w in f"{p.name} {p.brand.name if p.brand else ''} {p.model} {p.colour}".lower() for w in words)]
    keys = {"low": lambda p: (p.price, p.name.lower()), "high": lambda p: (-p.price, p.name.lower()),
            "new": lambda p: (-p.id,)}
    rows.sort(key=keys.get(sort, lambda p: (cat_of[p.id].sort if cat_of[p.id] else 999, p.name.lower())))
    page = max(page, 1)
    shown = rows[(page - 1) * PAGE:page * PAGE]
    photos = _photos(db, [p.id for p in shown])
    return {"items": [_card(db, p, shop.id, look, stock.get(p.id, 0), photos.get(p.id, [])) for p in shown],
            "total": len(rows), "more": len(rows) > page * PAGE,
            "categories": sorted(cats, key=lambda c: (cats[c], c)), "brands": brands}


def product(db: Session, shop: Shop, pid: int) -> dict | None:
    p = db.get(Product, pid)
    if p is None or not _sellable(p):
        return None
    look, stock = Lookup(db), _stock(db, shop.id)
    twins = []
    if (p.model or "").strip():
        twins = [x for x in db.execute(select(Product).where(
            Product.model == p.model, Product.brand_id == p.brand_id, Product.kind == p.kind,
            Product.active == True).order_by(Product.colour)).scalars()  # noqa: E712
            if _sellable(x) and (x.id == p.id or stock.get(x.id, 0) >= 1)]
    photos = _photos(db, [p.id])
    out = _card(db, p, shop.id, look, stock.get(p.id, 0), photos.get(p.id, []))
    out.update(photos=photos.get(p.id, []), description=p.description or "",
               colours=[{"id": x.id, "colour": x.colour or x.size or x.name} for x in twins] if len(twins) > 1 else [])
    if out["left"] < 1:
        out["elsewhere"] = [s.name for s in shops(db) if s.id != shop.id and _stock(db, s.id).get(p.id, 0) >= 1]
    return out


def lenses(db: Session, shop: Shop) -> list[dict]:
    """Spectacle lenses a frame can be fitted with. They are made to order, so
    stock does not matter. The ERP prices one lens; a customer buys a pair."""
    look, out = Lookup(db), []
    for p in db.execute(select(Product).where(Product.active == True, Product.in_app == True,  # noqa: E712
                                              Product.kind == "lens", Product.price > 0)
                        .order_by(Product.price, Product.name)).scalars():
        each = max(p.price - discounts.promo_off(db, p, shop.id), 0)
        out.append({"id": p.id, "name": p.name, "brand": p.brand.name if p.brand else "",
                    "description": p.description or "", "pair": round(each * 2, 2), "pair_mrp": round(p.price * 2, 2)})
    return out


# ---------------------------------------------------------------- the power of the lenses
RX_MODES = ("saved", "typed", "photo", "shop")


def _num(raw, what: str, low: float, high: float, step: float = 0.25) -> float | None:
    if raw in (None, ""):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise AppError(f"Check the {what}.", "rx")
    if not low <= v <= high or abs(v / step - round(v / step)) > 1e-6:
        raise AppError(f"Check the {what}: it goes from {low:g} to {high:g} in steps of {step:g}.", "rx")
    return v


def _eye(raw, side: str) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    e = {"sph": _num(raw.get("sph"), f"{side} SPH", -25, 25), "cyl": _num(raw.get("cyl"), f"{side} CYL", -10, 10),
         "axis": _num(raw.get("axis"), f"{side} axis", 0, 180, 1), "add": _num(raw.get("add"), f"{side} ADD", 0, 4)}
    if e["cyl"] and e["axis"] is None:
        raise AppError(f"The {side} eye has a CYL, so it needs an axis too.", "rx")
    return e


def _read_photo(raw) -> str:
    """Base64 of a picture; only real JPEG, PNG or WebP files get in."""
    head, _, body = str(raw or "").partition(",")
    try:
        data = base64.b64decode(body if head.startswith("data:") else head, validate=True)
    except (binascii.Error, ValueError):
        data = b""
    if not picture_type(data):
        raise AppError("Add a photo of the prescription.", "rx")
    if len(data) > 1_500_000:
        raise AppError("That photo is too large. Take it again a little further away.", "rx")
    return base64.b64encode(data).decode()


def picture_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _power(db: Session, acct: AppAccount, raw) -> dict:
    """What the customer said about their power, checked."""
    raw = raw if isinstance(raw, dict) else {}
    mode = raw.get("mode")
    if mode not in RX_MODES:
        raise AppError("Choose how to give us your power.", "rx")
    out = {"mode": mode, "od": {}, "os": {}, "pd": "", "rx": None, "photo": ""}
    if mode == "saved":
        rx = db.get(Prescription, int(raw["id"])) if str(raw.get("id") or "").isdigit() else None
        if rx is None or not acct.confirmed_at or rx.customer_id != acct.customer_id:
            raise AppError("Choose the prescription again.", "rx")
        out["rx"] = rx
        out["od"] = {"sph": rx.right_sphere, "cyl": rx.right_cylinder, "axis": rx.right_axis, "add": rx.right_add}
        out["os"] = {"sph": rx.left_sphere, "cyl": rx.left_cylinder, "axis": rx.left_axis, "add": rx.left_add}
        out["pd"] = f"{rx.pd:g}" if rx.pd else ""
    elif mode == "typed":
        out["od"], out["os"] = _eye(raw.get("od"), "right"), _eye(raw.get("os"), "left")
        if out["od"]["sph"] is None or out["os"]["sph"] is None:
            raise AppError("Enter the SPH of both eyes. Use 0 for an eye without power.", "rx")
        pd = _num(raw.get("pd"), "PD", 40, 80, 0.5)
        out["pd"] = f"{pd:g}" if pd else ""
    elif mode == "photo":
        out["photo"] = _read_photo(raw.get("photo"))
    return out


MODE_NOTE = {"saved": "power from their prescription", "typed": "power typed by the customer: check it",
             "photo": "photo of the prescription sent: fill in the power",
             "shop": "eyes to be tested at the shop before the lenses are made"}


# ---------------------------------------------------------------- orders
def _basket(db: Session, shop: Shop, items, *, acct: AppAccount | None = None) -> dict:
    """The basket priced and checked against the shop's stock. With acct, the
    powers are read as well and the order's lines are made."""
    if not isinstance(items, list) or not items:
        raise AppError("Your bag is empty.")
    if len(items) > 20:
        raise AppError("That is too many different items for one order.")
    look, stock = Lookup(db), _stock(db, shop.id)
    rows, lines, photos, notes, total, saved_rx = [], [], [], [], 0.0, None
    problem = ""
    for it in items:
        it = it if isinstance(it, dict) else {}
        pid, raw_qty = it.get("product_id"), it.get("qty", 1)
        p = db.get(Product, pid) if isinstance(pid, int) else None
        qty = raw_qty if isinstance(raw_qty, int) and not isinstance(raw_qty, bool) else 0
        if p is None or not _sellable(p):
            rows.append({"gone": True, "name": p.name if p else "An item", "problem": "No longer sold in the app."})
            problem = problem or "An item in your bag is no longer sold in the app. Remove it to go on."
            continue
        if not 1 <= qty <= MOST_QTY:
            raise AppError(f"Order between 1 and {MOST_QTY} of each item.")
        card = _card(db, p, shop.id, look, stock.get(p.id, 0), [])
        parts = [(p, qty)]
        lens = None
        if it.get("lens_id") is not None:
            lens = db.get(Product, it["lens_id"]) if isinstance(it["lens_id"], int) else None
            if lens is None or lens.kind != "lens" or not lens.active or not lens.in_app or not lens.price:
                problem = problem or "Those lenses are no longer sold. Choose the lenses again."
                rows.append({"gone": True, "name": p.name, "problem": "Choose the lenses again."})
                continue
            if not card["lenses"]:
                raise AppError(f"{p.name} cannot be fitted with lenses.")
        needs = bool(lens) or card["power"]
        power = _power(db, acct, it.get("rx")) if needs and acct else None
        if needs:
            each = qty        # contact lenses: this many boxes for each eye
            parts = [(p, qty)] if lens else []
            parts += [(lens or p, each, "od"), (lens or p, each, "os")]
        amount = 0.0
        for part in parts:
            item, n, eye = part[0], part[1], part[2] if len(part) > 2 else ""
            off = round(discounts.promo_off(db, item, shop.id) * n, 2)
            disc = pricing.line_discount(n, item.price, 0, off)
            amount += pricing.amounts(n, item.price, disc, item.tax_rate or 0.0, True)["total"]
            line = {"product_id": item.id, "qty": n, "unit_price": item.price, "discount": disc,
                    "tax_rate": item.tax_rate or 0.0, "incl_tax": True}
            if eye and power:
                e = power[eye]
                line.update(rx_eye=eye, rx_sph=e.get("sph"), rx_cyl=e.get("cyl"), rx_axis=e.get("axis"),
                            rx_add=e.get("add"), rx_pd=power["pd"])
            lines.append(line)
        want = qty * (1 if lens or not card["power"] else 2)
        short = stock.get(p.id, 0) < want
        stock[p.id] = stock.get(p.id, 0) - want
        left = int(max(stock[p.id] + want, 0))
        why = "" if not short else (f"Only {left} left at {shop.name}." if left else f"Not in stock at {shop.name}.")
        if short:
            problem = problem or f"{p.name}: {why}"
        if power:
            notes.append(f"{p.name}: {MODE_NOTE[power['mode']]}")
            if power["photo"]:
                photos.append((p.name[:160], power["photo"]))
            saved_rx = saved_rx or power["rx"]
        rows.append({"name": p.name, "amount": round(amount, 2), "left": left, "problem": why,
                     "lens": lens.name if lens else ""})
        total += amount
    return {"rows": rows, "total": round(total, 2), "problem": problem, "lines": lines, "photos": photos,
            "notes": notes, "rx": saved_rx}


def quote(db: Session, shop: Shop, items) -> dict:
    b = _basket(db, shop, items)
    return {k: b[k] for k in ("rows", "total", "problem")}


def place_order(db: Session, acct: AppAccount, data: dict) -> SalesOrder:
    shop = shop_of(db, data.get("shop_id"))
    waiting = db.execute(select(func.count(SalesOrder.id)).where(
        SalesOrder.app_account_id == acct.id, SalesOrder.status == "open",
        SalesOrder.app_confirmed_at.is_(None))).scalar() or 0
    if waiting >= MOST_WAITING:
        raise AppError(f"You have {waiting} orders waiting for the shop to confirm. "
                       "Cancel one, or call the shop, before you order more.")
    b = _basket(db, shop, data.get("items"), acct=acct)
    if b["problem"]:
        raise AppError(b["problem"])
    seen = data.get("total")
    if not isinstance(seen, (int, float)) or abs(b["total"] - seen) > 0.01:
        raise AppError("A price changed since you filled your bag. Check the new total, then order again.", "total")
    said = " ".join(str(data.get("note") or "").split())[:120]
    note = "; ".join(["App order", *b["notes"]])[:170] + (f". Customer: {said}" if said else "")
    rx = b["rx"]
    cust = db.get(Customer, acct.customer_id)
    patient = rx.patient_id if rx else (cust_svc.holder_patient(db, cust).id
                                        if acct.confirmed_at or acct.new_customer else None)
    order = order_svc.create_sales_order(
        db, shop_id=shop.id, customer_id=cust.id, lines=b["lines"], note=note,
        prescription_id=rx.id if rx else None, patient_id=patient, app_account_id=acct.id,
        number=next_in_series(db, SalesOrder.number, f"APP-{shop_prefix(db, shop.id)}-"))
    for item, photo in b["photos"]:
        db.add(AppRxPhoto(order_id=order.id, item=item, data=photo))
    acct.shop_id = shop.id
    from .india import money
    notices.post(db, shop_id=shop.id, kind="app_order", title=f"New app order {order.number}",
                 body=f"{acct.name}, {acct.phone}: {money(order.total)}. Check it and press Confirm.",
                 link=f"/orders/{order.id}")
    return order


def _my_orders(acct: AppAccount):
    """Theirs to see: what this account ordered; all of the customer's once the shop confirmed them."""
    mine = SalesOrder.app_account_id == acct.id
    return or_(mine, SalesOrder.customer_id == acct.customer_id) if acct.confirmed_at else mine


def order_state(order: SalesOrder) -> tuple[str, str]:
    """(step, what it means for the customer)"""
    if order.status == "cancelled":
        return "cancelled", "Cancelled"
    if order.status == "completed" or order.workflow_stage == "delivered":
        return "collected", "Collected"
    if order.workflow_stage == "ready_for_pickup":
        return "ready", "Ready to collect"
    if order.app_account_id and not order.app_confirmed_at:
        return "placed", "Waiting for the shop to confirm"
    if order.workflow_stage in ("", "draft"):
        return "confirmed", "Confirmed by the shop"
    return "making", "Being made"


def can_cancel(order: SalesOrder) -> bool:
    return bool(order.app_account_id and order.status == "open" and not order.app_confirmed_at
                and order.workflow_stage in ("", "draft"))


def _order_row(db: Session, o: SalesOrder, names: dict[int, str]) -> dict:
    step, label = order_state(o)
    first = db.execute(select(SalesOrderLine.description).where(SalesOrderLine.order_id == o.id)
                       .order_by(SalesOrderLine.id)).scalars().all()
    when = o.created_at or o.order_date
    return {"id": o.id, "number": o.number, "step": step, "label": label, "total": round(o.total or 0, 2),
            "at": when.strftime("%Y-%m-%dT%H:%M:%SZ") if when else "", "shop": names.get(o.shop_id, ""),
            "items": list(dict.fromkeys(first))}


def my_orders(db: Session, acct: AppAccount) -> list[dict]:
    names = dict(db.execute(select(Shop.id, Shop.name)).all())
    return [_order_row(db, o, names) for o in db.execute(
        select(SalesOrder).where(_my_orders(acct)).order_by(SalesOrder.created_at.desc()).limit(50)).scalars()]


def find_order(db: Session, acct: AppAccount, oid: int) -> SalesOrder | None:
    return db.execute(select(SalesOrder).where(SalesOrder.id == oid, _my_orders(acct))).scalars().first()


def order_detail(db: Session, order: SalesOrder) -> dict:
    shop = db.get(Shop, order.shop_id)
    money = order_svc.order_money(db, order)
    out = _order_row(db, order, {order.shop_id: shop.name if shop else ""})
    lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)
                       .order_by(SalesOrderLine.id)).scalars().all()
    out.update(
        lines=[{"name": ln.description, "qty": ln.qty, "total": round(ln.line_total or 0, 2),
                "eye": {"od": "Right eye", "os": "Left eye", "ou": "Both eyes"}.get(ln.rx_eye, ""),
                "power": order_svc.rx_line(ln)} for ln in lines],
        paid=max(money["paid"], 0), due=0 if order.status == "cancelled" else money["due"],
        expected=order.expected_date.strftime("%Y-%m-%d") if order.expected_date else "",
        can_cancel=can_cancel(order), shop_phone=shop.phone if shop else "", shop_address=shop.address if shop else "",
        photos=db.execute(select(func.count(AppRxPhoto.id)).where(AppRxPhoto.order_id == order.id)).scalar() or 0)
    return out


def cancel_order(db: Session, acct: AppAccount, order: SalesOrder) -> None:
    if order.status == "cancelled":
        return
    if not can_cancel(order):
        raise AppError("The shop has already started on this order. Call them to cancel it.")
    if order_svc.order_money(db, order)["paid"] > 0.009:
        raise AppError("You have paid towards this order. Call the shop to cancel it and get the money back.")
    order_svc.cancel_order(db, order.id)
    order.cancel_reason = "Cancelled by the customer in the app"
    _done_with(db, order)
    notices.post(db, shop_id=order.shop_id, kind="app_order", title=f"{order.number} was cancelled in the app",
                 body=f"{acct.name}, {acct.phone}. The stock held for it is free again.", link=f"/orders/{order.id}")


def _done_with(db: Session, order: SalesOrder, user_id: int | None = None) -> None:
    """The "press Confirm" notice has had its answer."""
    for n in db.execute(select(ShopNotice).where(ShopNotice.kind == "app_order", ShopNotice.read_at.is_(None),
                                                 ShopNotice.link == f"/orders/{order.id}")).scalars().all():
        notices.mark_read(db, n, user_id)


def confirm_order(db: Session, order: SalesOrder, user_id: int | None) -> None:
    """Staff: the order and its power are checked. What the shop does not have
    is asked for from head office, as for an order taken at the counter."""
    if not order.app_account_id:
        raise ValueError("this order was not placed in the app")
    if order.status != "open":
        raise ValueError(f"the order is {order.status}")
    if order.app_confirmed_at:
        return
    from .stock_requests import request_for_order
    order.app_confirmed_at = datetime.utcnow()
    _done_with(db, order, user_id)
    request_for_order(db, order, user_id)


def missing_power(db: Session, order: SalesOrder) -> list[str]:
    """Lens lines of the order that have no power yet."""
    look = Lookup(db)
    return [ln.description for ln in db.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order.id).order_by(SalesOrderLine.id)).scalars()
        if ln.rx_sph is None and look.has_power(db.get(Product, ln.product_id))]


# ---------------------------------------------------------------- prescriptions
def prescriptions(db: Session, acct: AppAccount) -> list[dict]:
    if not acct.confirmed_at:
        return []
    names = dict(db.execute(select(Patient.id, Patient.name).where(Patient.customer_id == acct.customer_id)).all())
    out = []
    for r in db.execute(select(Prescription).where(Prescription.customer_id == acct.customer_id)
                        .order_by(Prescription.id.desc()).limit(30)).scalars():
        when = r.issued_on or r.created_at
        out.append({"id": r.id, "number": r.number, "for": names.get(r.patient_id) or acct.name,
                    "date": when.strftime("%Y-%m-%d") if when else "", "pd": r.pd,
                    "od": {"sph": r.right_sphere, "cyl": r.right_cylinder, "axis": r.right_axis, "add": r.right_add},
                    "os": {"sph": r.left_sphere, "cyl": r.left_cylinder, "axis": r.left_axis, "add": r.left_add}})
    return out


# ---------------------------------------------------------------- eye tests
def _slot_times(day: datetime) -> list[datetime]:
    from ..routers.clinical_rt import DAY_END, DAY_START, SLOT_MIN
    start = day.replace(hour=DAY_START, minute=0, second=0, microsecond=0)
    return [start + timedelta(minutes=i * SLOT_MIN) for i in range((DAY_END - DAY_START) * 60 // SLOT_MIN)]


def _day(raw) -> datetime:
    try:
        day = datetime.strptime(str(raw)[:10], "%Y-%m-%d")
    except ValueError:
        raise AppError("Choose a day.", "date")
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if not today <= day < today + timedelta(days=BOOK_DAYS):
        raise AppError(f"Choose a day in the next {BOOK_DAYS} days.", "date")
    return day


def free_slots(db: Session, shop: Shop, raw_day) -> list[str]:
    """Half hours nobody has booked with the shop; the first is at least an hour away."""
    day = _day(raw_day)
    taken = set(db.execute(select(Appointment.slot).where(
        Appointment.shop_id == shop.id, Appointment.doctor_id.is_(None), Appointment.status == "booked",
        Appointment.slot >= day, Appointment.slot < day + timedelta(days=1))).scalars())
    soon = datetime.now() + timedelta(hours=1)
    return [t.strftime("%H:%M") for t in _slot_times(day)
            if t >= soon and not any(t <= x < t + timedelta(minutes=30) for x in taken)]


def book(db: Session, acct: AppAccount, data: dict) -> Appointment:
    shop = shop_of(db, data.get("shop_id"))
    purpose = data.get("purpose")
    if purpose not in PURPOSES:
        raise AppError("Choose what you are coming for.", "purpose")
    if len([b for b in bookings(db, acct) if b["can_cancel"]]) >= MOST_BOOKINGS:
        raise AppError(f"You already have {MOST_BOOKINGS} bookings. Cancel one to book another.")
    time = str(data.get("time") or "")
    if time not in free_slots(db, shop, data.get("date")):
        raise AppError("That time has just been taken. Choose another.", "time")
    slot = datetime.strptime(f"{str(data['date'])[:10]} {time}", "%Y-%m-%d %H:%M")
    appt = Appointment(customer_id=acct.customer_id, shop_id=shop.id, slot=slot, purpose=purpose, status="booked",
                       notes=f"Booked in the app by {acct.name}"[:200], app_account_id=acct.id)
    db.add(appt)
    db.flush()
    notices.post(db, shop_id=shop.id, kind="app_booking", title=f"{PURPOSES[purpose]} booked in the app",
                 body=f"{acct.name}, {acct.phone}: {slot:%d/%m/%Y at %H:%M}.",
                 link=f"/appointments/day?date={slot:%Y-%m-%d}")
    return appt


def bookings(db: Session, acct: AppAccount) -> list[dict]:
    names = dict(db.execute(select(Shop.id, Shop.name)).all())
    mine = Appointment.app_account_id == acct.id
    if acct.confirmed_at:
        mine = or_(mine, Appointment.customer_id == acct.customer_id)
    now = datetime.now()
    return [{"id": a.id, "slot": a.slot.strftime("%Y-%m-%dT%H:%M"), "shop": names.get(a.shop_id, ""),
             "purpose": PURPOSES.get(a.purpose, "Visit"), "status": a.status,
             "can_cancel": a.status == "booked" and a.slot > now}
            for a in db.execute(select(Appointment).where(mine).order_by(Appointment.slot.desc()).limit(20)).scalars()]


def cancel_booking(db: Session, acct: AppAccount, aid: int) -> None:
    if not any(b["id"] == aid and b["can_cancel"] for b in bookings(db, acct)):
        raise AppError("That booking can no longer be cancelled here. Call the shop.")
    appt = db.get(Appointment, aid)
    appt.status = "cancelled"
    notices.post(db, shop_id=appt.shop_id, kind="app_booking", title="A booking was cancelled in the app",
                 body=f"{acct.name}, {acct.phone}: {appt.slot:%d/%m/%Y at %H:%M}.",
                 link=f"/appointments/day?date={appt.slot:%Y-%m-%d}")


# ---------------------------------------------------------------- for the staff
def account_of(db: Session, customer_id: int) -> AppAccount | None:
    return db.execute(select(AppAccount).where(AppAccount.customer_id == customer_id, AppAccount.closed_at.is_(None))
                      .order_by(AppAccount.id.desc())).scalars().first()


def with_accounts(db: Session, customer_ids: list[int]) -> set[int]:
    return set(db.execute(select(AppAccount.customer_id).where(
        AppAccount.customer_id.in_(customer_ids), AppAccount.closed_at.is_(None))).scalars())


def add_photo(db: Session, p: Product, data: bytes) -> ProductPhoto:
    kind = picture_type(data)
    if not kind:
        raise ValueError("choose a JPEG, PNG or WebP picture")
    if len(data) > 5_000_000:
        raise ValueError("that picture is larger than 5 MB")
    name = f"{p.id}-{secrets.token_hex(6)}.{kind.split('/')[1].replace('jpeg', 'jpg')}"
    (photo_folder() / name).write_bytes(data)
    row = ProductPhoto(product_id=p.id, file=name)
    db.add(row)
    db.flush()
    return row


def drop_photo(db: Session, row: ProductPhoto) -> None:
    db.delete(row)
    db.flush()
    (photo_folder() / row.file).unlink(missing_ok=True)
