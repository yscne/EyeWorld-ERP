"""Customer experience: public eyewear catalog + appointment/inquiry intake.

No login required — this is the walk-in / online storefront face of OptiFlow.
Customers browse categories (frames, sunglasses, lenses, contacts, services,
accessories) with imagery, view a product, and book an eye exam; the booking
lands in the CRM appointments queue and the inquiry creates/updates a customer
record so staff can follow up.
"""
from __future__ import annotations

import os
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..db import get_main_session
from ..models import Appointment, Customer, Product, Shop
from ..security import RateLimiter, client_ip
from ..web import _product_img, templates

router = APIRouter()

_booking_limiter = RateLimiter(
    window_seconds=900,
    max_events=1000 if os.environ.get("OPTIFLOW_TEST_MODE") == "1" else 5,
)


def _ensure_storefront_enabled() -> None:
    sf = (config.load_config().get("storefront") or {})
    if sf.get("enabled") is False:
        raise HTTPException(404, "Storefront disabled")

KIND_CATEGORIES: dict[str, dict] = {
    "frame": {"label": "Spectacle Frames", "hero": "/static/img/cx/hero-frames.jpeg",
              "blurb": "Designer & everyday frames — titanium, acetate, rimless."},
    "sunglass": {"label": "Sunglasses", "hero": "/static/img/cx/sunglasses.jpeg",
                 "blurb": "Polarized and UV400 sunwear from the brands you love."},
    "lens": {"label": "Rx Lenses", "hero": "/static/img/cx/lens-tech.jpeg",
             "blurb": "Single vision, progressive, blue-cut and photochromic."},
    "contact_lens": {"label": "Contact Lenses", "hero": "/static/img/cx/contact-lenses.jpeg",
                     "blurb": "Daily, monthly and toric lenses with fitting support."},
    "service": {"label": "Eye Care Services", "hero": "/static/img/cx/eye-exam.jpeg",
                "blurb": "Comprehensive exams, consultations and fittings."},
    "accessory": {"label": "Accessories", "hero": "/static/img/cx/accessories.jpeg",
                  "blurb": "Cases, cloths, sprays and care essentials."},
}


def _kind_of(p: Product) -> str:
    if p.kind == "frame":
        cat = getattr(p.category, "name", "") or ""
        if "Sunglasses" in str(cat):
            return "sunglass"
    return p.kind


@router.get("/shop", response_class=HTMLResponse)
def shop_home(request: Request, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    rows = db.execute(select(Product).where(Product.active == True)
                      .order_by(Product.kind, Product.name)).scalars().all()  # noqa: E712
    cats: dict[str, list] = {}
    for p in rows:
        cats.setdefault(_kind_of(p), []).append(p)
    tiles = []
    for kind, meta in KIND_CATEGORIES.items():
        prods = cats.get(kind, [])
        if not prods:
            continue
        tiles.append({"kind": kind, "label": meta["label"], "hero": meta["hero"],
                      "count": len(prods)})
    return templates.TemplateResponse(request, "shop_home.html", {
        "tiles": tiles, "hero": "/static/img/cx/showroom.jpeg",
        "storefront": "/static/img/cx/storefront.jpeg"})


@router.get("/shop/c/{kind}", response_class=HTMLResponse)
def shop_category(request: Request, kind: str, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    meta = KIND_CATEGORIES.get(kind)
    if not meta:
        return RedirectResponse("/shop", status_code=303)
    rows = db.execute(select(Product).where(Product.active == True)
                      .order_by(Product.name)).scalars().all()  # noqa: E712
    prods = [p for p in rows if _kind_of(p) == kind]
    return templates.TemplateResponse(request, "shop_category.html", {
        "kind": kind, "meta": meta, "prods": prods})


@router.get("/shop/p/{pid}", response_class=HTMLResponse)
def shop_product(request: Request, pid: int, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    p = db.get(Product, pid)
    if not p or not p.active:
        return RedirectResponse("/shop", status_code=303)
    meta = KIND_CATEGORIES.get(_kind_of(p), {})
    related = [x for x in db.execute(select(Product).where(
        Product.active == True).order_by(Product.name)).scalars()  # noqa: E712
        if _kind_of(x) == _kind_of(p) and x.id != pid][:4]
    return templates.TemplateResponse(request, "shop_product.html", {
        "p": p, "meta": meta, "related": related, "img": _product_img(p.sku, p.kind)})


@router.get("/shop/3d", response_class=HTMLResponse)
def shop_3d(request: Request, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    rows = db.execute(select(Product).where(
        Product.active == True,  # noqa: E712
        Product.kind.in_(["frame", "contact_lens"]))).scalars().all()
    return templates.TemplateResponse(request, "shop_3d.html", {
        "rows": rows, "hero": "/static/img/cx/showroom.jpeg"})


def _open_shops(db: Session) -> list[Shop]:
    return list(db.execute(select(Shop).where(Shop.active == True).order_by(Shop.id)).scalars())  # noqa: E712


@router.get("/shop/book", response_class=HTMLResponse)
def shop_book_form(request: Request, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    return templates.TemplateResponse(request, "shop_book.html", {"error": "", "shops": _open_shops(db)})


@router.post("/shop/book")
async def shop_book_submit(request: Request, db: Session = Depends(get_main_session)):
    _ensure_storefront_enabled()
    form = await request.form()
    shops = _open_shops(db)
    visit = next((s.id for s in shops if str(s.id) == form.get("shop_id")), None)
    if visit is None and len(shops) == 1:
        visit = shops[0].id
    # Honeypot trap for automated spam bots
    if str(form.get("website", "") or "").strip():
        return RedirectResponse("/shop/booked", status_code=303)
    if not _booking_limiter.allow(client_ip(request)):
        return templates.TemplateResponse(request, "shop_book.html", {
            "shops": shops,
            "error": "Too many booking requests from your connection. Please try again later."},
            status_code=429)
    name = str(form.get("name", "")).strip()
    phone = str(form.get("phone", "")).strip()
    digits = re.sub(r"\D", "", phone)
    when = str(form.get("when", "")).strip()
    service = str(form.get("service", "Eye Exam")).strip()
    if not name or len(digits) < 7 or len(digits) > 15:
        return templates.TemplateResponse(request, "shop_book.html", {
            "shops": shops, "error": "Please provide your name and a valid phone number."})
    if visit is None and shops:
        return templates.TemplateResponse(request, "shop_book.html", {
            "shops": shops, "error": "Please choose the shop you want to visit."})
    cust = db.execute(select(Customer).where(Customer.phone == phone)
                      ).scalars().first()
    if not cust:
        cust = Customer(name=name, phone=phone,
                        notes=f"Web inquiry {datetime.utcnow():%Y-%m-%d}")
        db.add(cust)
        db.flush()
        from ..services.customers import holder_patient
        holder_patient(db, cust)
    ap = Appointment(customer_id=cust.id, shop_id=visit or 1, slot=_parse_when(when),
                     purpose="exam" if "exam" in service.lower() else "consult",
                     status="booked", notes=f"Booked from storefront by {name}")
    db.add(ap)
    db.commit()
    return RedirectResponse("/shop/booked", status_code=303)


@router.get("/shop/booked", response_class=HTMLResponse)
def shop_booked(request: Request):
    return templates.TemplateResponse(request, "shop_booked.html", {})


def _parse_when(raw: str) -> datetime:
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return datetime.utcnow()
