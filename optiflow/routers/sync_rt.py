"""Sync console + products admin."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_main_session, session_scope
from ..models import (ChangeLog, MergeLog, PriceChange, Product, Shop, SyncState,
                      Brand, Category)
from ..services import numbering, sync_client, tax_categories
from ..services.sync_capture import get_cursor, register_sync_models
from ..web import render, redirect, bind

router = APIRouter()


@router.get("/sync")
def sync_console(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can access the Sync Console")
    pushed_seq = int(get_cursor(db, "pushed_seq") or 0)
    pending = db.execute(select(func.count(ChangeLog.seq)).where(ChangeLog.seq > pushed_seq)).scalar() or 0
    merges = db.execute(select(MergeLog).order_by(MergeLog.id.desc()).limit(50)).scalars().all()
    shops = db.execute(select(Shop)).scalars().all()
    cursors = db.execute(select(SyncState)).scalars().all()
    return render(request, "sync.html", {
        "user": user, "pending": pending, "merges": merges, "shops": shops,
        "cursors": cursors, "mode": config.mode(),
        "sync_cfg": config.sync_config(), "page_title": "Sync Console",
    })


@router.post("/sync/run")
def sync_run(user=Depends(auth.require_user)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can trigger sync")
    sync_client.push_to_hq()
    sync_client.pull_from_hq()
    return redirect("/sync")


@router.post("/sync/simulate-fanout")
async def simulate_fanout(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    """One-to-many dry run: what would each shop receive from HQ right now?

    Read-only — mirrors the /sync/pull filter (HQ_OWNED + assets + staff)
    without writing anything.
    """
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can run the simulator")
    body = await _json_body_local(request)
    since_default = int(body.get("since", 0) or 0)
    from ..models import ChangeLog as CL
    from ..services.merge import HQ_OWNED
    entities = HQ_OWNED | {"assets", "staff"}
    rows = db.execute(
        select(CL).where(CL.entity.in_(entities)).order_by(CL.seq)
    ).scalars().all()
    latest = rows[-1].seq if rows else 0
    per_shop = []
    for shop in shops_list(db):
        # a registered shop's cursor lives on the shop node; simulate two
        # cases: its tracked cursor if we ever recorded one, and full bootstrap
        since = since_default
        per_shop.append({
            "code": shop.code, "name": shop.name, "since": since,
            "would_receive": _fanout_counts(rows, since),
            "bootstrap": _fanout_counts(rows, 0),
        })
    return {
        "ok": True, "latest": latest,
        "entities_propagated": sorted(entities),
        "per_shop": per_shop,
    }


async def _json_body_local(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


def _fanout_counts(rows, since: int) -> dict:
    out: dict[str, int] = {}
    for r in rows:
        if r.seq > since:
            out[r.entity] = out.get(r.entity, 0) + 1
    return out


def shops_list(db: Session):
    return db.execute(select(Shop).order_by(Shop.code)).scalars().all()


# ---------------------------------------------------------------- shops admin
@router.get("/shops")
def shops_page(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Only admin/manager can manage shops")
    from ..models import Staff
    rows = db.execute(select(Shop).order_by(Shop.code)).scalars().all()
    staff_rows = db.execute(select(Staff).where(Staff.active == True)).scalars().all()  # noqa: E712
    staff_by_shop: dict[int, list] = {}
    for st in staff_rows:
        staff_by_shop.setdefault(st.shop_id, []).append(st)
    # per-shop health: sales count + revenue
    from ..models import Sale
    from sqlalchemy import func as _f
    sales_stats = {
        r[0]: (int(r[1]), float(r[2])) for r in db.execute(
            select(Sale.shop_id, _f.count(Sale.id), _f.coalesce(_f.sum(Sale.total), 0.0))
            .where(Sale.ref_sale_id.is_(None))
            .group_by(Sale.shop_id)).all()
    }
    return render(request, "shops.html", {
        "user": user, "rows": rows, "staff_by_shop": staff_by_shop,
        "sales_stats": sales_stats, "mode": config.mode(),
        "page_title": "Shops & Branches"})


@router.post("/shops")
async def shop_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Only admin can add shops")
    from ..services.shops import ensure_shop
    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "shop name required")
    shop = ensure_shop(
        db, name=name, code=(form.get("code") or "").strip(),
        address=form.get("address", ""), phone=form.get("phone", ""),
        manager_name=(form.get("manager_name") or "").strip(),
    )
    return redirect("/shops")


@router.get("/shops/{shop_id}/edit")
def shop_edit(shop_id: int, request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Only admin can change a shop's details")
    shop = db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(404)
    return render(request, "shop_edit.html", {"user": user, "shop": shop,
                                              "prefix": numbering.shop_prefix(db, shop.id),
                                              "page_title": f"Edit {shop.name}"})


@router.post("/shops/{shop_id}/edit")
async def shop_update(shop_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Name, address, phone, GSTIN and state of a branch: printed on its
    receipts and invoices."""
    if user.role != "admin":
        raise HTTPException(403, "Only admin can change a shop's details")
    from ..services.sync_capture import capture, txn
    shop = db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(404)
    form = await request.form()
    name = " ".join(str(form.get("name") or "").split())
    if not name:
        raise HTTPException(400, "the shop needs a name")
    gstin = str(form.get("gstin") or "").strip().upper()
    if gstin and len(gstin) != 15:
        raise HTTPException(400, "a GSTIN has 15 characters — check it or leave it blank")
    # a new branch name brings a new order ID start, unless one was typed in
    was = numbering.shop_prefix(db, shop.id)
    prefix = str(form.get("order_prefix") or "").strip().upper() or was
    if prefix == was and name != shop.name \
            and was == numbering.suggest_prefix(db, shop.name, shop.id):
        prefix = numbering.suggest_prefix(db, name, shop.id)
    try:
        prefix = prefix if prefix == was else numbering.check_prefix(db, prefix, shop.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with txn() as t:
        shop.order_prefix = prefix
        shop.name = name[:120]
        shop.address = str(form.get("address") or "").strip()[:200]
        shop.phone = str(form.get("phone") or "").strip()[:40]
        shop.gstin = gstin[:20]
        shop.state = str(form.get("state") or "").strip()[:40] or shop.state
        capture(db, shop, "update", t)
    db.commit()
    return redirect("/shops")


def _brand_for(db: Session, name: str) -> int | None:
    """Manufacturer id for a typed name; an unknown one is registered."""
    from ..services.sync_capture import capture, txn
    name = " ".join(str(name or "").split())[:80]
    if not name:
        return None
    brand = db.execute(select(Brand).where(func.lower(Brand.name) == name.lower())).scalars().first()
    if brand is None:
        brand = Brand(name=name)
        with txn() as t:
            db.add(brand)
            db.flush()
            capture(db, brand, "insert", t)
    elif not brand.active:
        brand.active = True
    return brand.id


def _barcode_clash(db: Session, code: str, pid: int = 0) -> str:
    """A scan must identify exactly one product."""
    other = db.execute(select(Product).where(Product.barcode == code, Product.id != pid)
                       ).scalars().first() if code else None
    return f"Barcode {code} is already used by {other.name}." if other else ""


@router.get("/products")
def products(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Product).order_by(Product.sku)).scalars().all()
    from ..services.common import stock_map
    qty = stock_map(db)
    brands = db.execute(select(Brand).where(Brand.active == True).order_by(Brand.name)).scalars().all()  # noqa: E712
    look = tax_categories.Lookup(db)
    return render(request, "products.html", {"user": user, "rows": rows, "qty": qty, "look": look,
                                             "brands": brands,
                                             "page_title": "Products & Prices"})


@router.post("/products")
async def product_save(request: Request, user=Depends(auth.require_perm("inventory")), db: Session = Depends(get_main_session)):
    from urllib.parse import quote
    data = await bind(request, Product, ["sku", "name", "kind", "cost", "price",
                                         "tax_rate", "barcode", "min_level", "track_serial"])
    name = str(data.get("name", "") or "").strip()
    if not name:
        raise HTTPException(400, "product name is required")
    price = float(data.get("price", 0) or 0)
    cost = float(data.get("cost", 0) or 0)
    if price < 0 or cost < 0:
        raise HTTPException(400, "cost and price cannot be negative")
    form = await request.form()
    look = tax_categories.Lookup(db)
    raw_cat = str(form.get("category_id") or "")
    cat = look.by_id.get(int(raw_cat)) if raw_cat.isdigit() else look.category(
        Product(name=name, sku="", kind=str(data.get("kind") or "frame")))
    if cat:
        # kind, GST rate and HSN follow the category
        data["category_id"], data["kind"] = cat.id, cat.kind or data.get("kind", "frame")
        data["tax_rate_id"] = cat.tax_rate_id
        if str(form.get("tax_rate") or "").strip() == "" and look.tax(cat) is not None:
            data["tax_rate"] = look.tax(cat)
    if str(form.get("tax_rate") or "").strip() == "" and data.get("tax_rate") in (None, ""):
        raise HTTPException(400, "pick a category, or enter the tax rate")
    tax = float(data.get("tax_rate") or 0)
    if not (0 <= tax <= 1):
        raise HTTPException(400, "tax rate must be between 0 and 1 (e.g. 0.15 for 15%)")
    if data.get("sku"):
        dup = db.execute(select(Product).where(Product.sku == data["sku"])).scalars().first()
        if dup:
            raise HTTPException(409, f"SKU {data['sku']} already exists (used by {dup.name})")
    if not data.get("sku"):
        n = (db.execute(select(func.count(Product.id))).scalar() or 0) + 1
        data["sku"] = f"{data.get('kind', 'item')[:3].upper()}-{n:05d}"
    data["barcode"] = str(data.get("barcode", "") or "").strip()
    clash = _barcode_clash(db, data["barcode"])
    if clash:
        raise HTTPException(409, clash)
    data["brand_id"] = _brand_for(db, form.get("brand", ""))
    p = Product(**data)
    from ..services.sync_capture import capture, txn
    with txn() as t:
        db.add(p)
        db.flush()
        capture(db, p, "insert", t)
    db.commit()
    return redirect("/products")


@router.get("/products/{pid}/edit")
def product_edit(pid: int, request: Request, user=Depends(auth.require_perm("inventory")),
                 db: Session = Depends(get_main_session)):
    p = db.get(Product, pid)
    if not p:
        raise HTTPException(404)
    brands = db.execute(select(Brand).where(Brand.active == True).order_by(Brand.name)).scalars().all()  # noqa: E712
    cats = db.execute(select(Category).where(Category.active == True).order_by(Category.name)).scalars().all()  # noqa: E712
    look = tax_categories.Lookup(db)
    return render(request, "product_edit.html", {
        "user": user, "p": p, "brands": brands, "cats": cats,
        "cat_tax": {c.id: look.tax(c) for c in cats}, "cat_hsn": {c.id: c.hsn_code for c in cats},
        "page_title": f"Edit {p.sku}"})


@router.post("/products/{pid}/edit")
async def product_edit_save(pid: int, request: Request, user=Depends(auth.require_perm("inventory")),
                            db: Session = Depends(get_main_session)):
    from urllib.parse import quote
    from ..services.sync_capture import capture, txn
    p = db.get(Product, pid)
    if not p:
        raise HTTPException(404)
    form = await request.form()
    name = str(form.get("name", "") or "").strip()
    sku = str(form.get("sku", "") or "").strip()
    price = float(form.get("price", 0) or 0)
    cost = float(form.get("cost", 0) or 0)
    tax = float(form.get("tax_rate", p.tax_rate) or 0)
    min_level = float(form.get("min_level", p.min_level) or 0)
    if not name:
        return redirect(f"/products/{pid}/edit?error={quote('Product name is required.')}")
    if price < 0 or cost < 0 or min_level < 0:
        return redirect(f"/products/{pid}/edit?error={quote('Cost, price and minimum level cannot be negative.')}")
    if not (0 <= tax <= 1):
        return redirect(f"/products/{pid}/edit?error={quote('Tax rate must be between 0 and 1 (e.g. 0.15 for 15%).')}")
    if sku and sku != p.sku:
        dup = db.execute(select(Product).where(Product.sku == sku, Product.id != pid)).scalars().first()
        if dup:
            return redirect(f"/products/{pid}/edit?error={quote('SKU ' + sku + ' is already used by ' + dup.name + '.')}")
    barcode = str(form.get("barcode", "") or "").strip()
    clash = _barcode_clash(db, barcode, pid) if barcode != p.barcode else ""
    if clash:
        return redirect(f"/products/{pid}/edit?error={quote(clash)}")
    p.name = name
    p.sku = sku or p.sku
    p.kind = str(form.get("kind", p.kind) or p.kind)
    p.barcode = barcode
    old_price = float(p.price or 0.0)
    p.cost, p.price, p.tax_rate, p.min_level = cost, price, tax, min_level
    p.unit = str(form.get("unit", "") or p.unit or "pcs")
    p.model = str(form.get("model", "") or "")
    p.colour = str(form.get("colour", "") or "")
    p.size = str(form.get("size", "") or "")
    try:
        p.hsn_code = tax_categories.check_hsn(form.get("hsn_code"))
    except ValueError as e:
        db.rollback()
        return redirect(f"/products/{pid}/edit?error={quote(str(e))}")
    p.description = str(form.get("description", "") or "")
    p.track_serial = form.get("track_serial") in ("on", "true", "1")
    p.active = form.get("active") in ("on", "true", "1")
    cat_id = int(form.get("category_id", 0) or 0)
    p.brand_id = _brand_for(db, form.get("brand", ""))
    p.category_id = cat_id or None
    look = tax_categories.Lookup(db)
    cat = look.by_id.get(cat_id)
    if cat and look.tax(cat) is not None and abs(look.tax(cat) - tax) < 1e-9:
        p.tax_rate_id = cat.tax_rate_id
    repl = int(form.get("replacement_months", 0) or 0)
    p.replacement_months = max(0, repl)
    with txn() as t:
        capture(db, p, "update", t)
        if round(old_price, 4) != round(price, 4):
            pc = PriceChange(
                product_id=p.id, old_price=old_price, new_price=price,
                reason=str(form.get("reason", "Product edit") or "Product edit")[:200],
                user_id=user.id,
            )
            db.add(pc)
            db.flush()
            capture(db, pc, "insert", t)
    db.commit()
    return redirect("/products")


@router.post("/products/{pid}/price")
async def product_price(pid: int, request: Request, user=Depends(auth.require_perm("inventory")), db: Session = Depends(get_main_session)):
    form = await request.form()
    p = db.get(Product, pid)
    if p:
        old_price = float(p.price or 0.0)
        price = float(form.get("price", p.price) or p.price)
        cost = float(form.get("cost", p.cost) or p.cost)
        if price < 0 or cost < 0:
            raise HTTPException(400, "cost and price cannot be negative")
        p.price = price
        p.cost = cost
        from ..services.sync_capture import capture, txn
        with txn() as t:
            capture(db, p, "update", t)
            if round(old_price, 4) != round(price, 4):
                pc = PriceChange(
                    product_id=p.id, old_price=old_price, new_price=price,
                    reason=str(form.get("reason", "Quick price update") or "Quick price update")[:200],
                    user_id=user.id,
                )
                db.add(pc)
                db.flush()
                capture(db, pc, "insert", t)
        db.commit()
    return redirect("/products")
