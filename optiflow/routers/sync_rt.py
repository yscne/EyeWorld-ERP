"""Sync console + products admin."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_main_session, session_scope
from ..models import (ChangeLog, MergeLog, PriceChange, Product, ProductPhoto, Shop, SyncState,
                      Brand, Category)
from ..services import access, numbering, shop_supply, sync_client, tax_categories
from ..services.shops import may_manage
from ..services.sync_capture import get_cursor, register_sync_models
from ..web import may_use_shop, render, redirect, bind

router = APIRouter()


def _sync_open(user) -> None:
    access.require(user, "/sync")


def _answers(ip: str, port: int) -> bool:
    """The program may be listening for this computer alone (127.0.0.1)."""
    import socket
    try:
        with socket.create_connection((ip, port), timeout=0.5):
            return True
    except OSError:
        return False


def _served_by_tailscale(port: int) -> list[str]:
    """https addresses that Tailscale passes on to this program (tailscale serve)."""
    import json
    import subprocess
    try:
        r = subprocess.run(["tailscale", "serve", "status", "--json"], capture_output=True, text=True, timeout=2)
        web = (json.loads(r.stdout) or {}).get("Web") or {}
        return [f"https://{host.removesuffix(':443')}" for host, site in web.items()
                if str(((site.get("Handlers") or {}).get("/") or {}).get("Proxy", "")).rstrip("/").endswith(f":{port}")]
    except Exception:
        return []


def _addresses(port: int) -> list[dict]:
    """Addresses the shop computers can use to reach this computer. Only ones that answer."""
    import socket
    import subprocess
    out = [{"how": "Over Tailscale (from any shop)", "url": url} for url in _served_by_tailscale(port)]
    try:
        r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=2)
        for ip in r.stdout.split():
            out.append({"how": "Over Tailscale (from any shop)", "url": f"http://{ip}:{port}"})
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if ip.startswith("100.") and any(ip in a["url"] for a in out):
            pass
        elif ip.startswith("100."):
            out.append({"how": "Over Tailscale (from any shop)", "url": f"http://{ip}:{port}"})
        else:
            out.append({"how": "On this shop's own network only", "url": f"http://{ip}:{port}"})
    except Exception:
        pass
    return [a for a in out if a["url"].startswith("https://") or _answers(a["url"].split("//")[1].split(":")[0], port)]


@router.get("/phone")
def phone_connect(request: Request, user=Depends(auth.require_user)):
    """The address of this computer as a code to scan, for staff who work on a phone."""
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    addresses = [{"url": a["url"], "wifi": "Tailscale" not in a["how"]} for a in _addresses(port)
                 if "//127." not in a["url"]]
    addresses.sort(key=lambda a: not a["wifi"])
    return render(request, "phone_connect.html", {"user": user, "page_title": "Use on a phone",
                                                  "addresses": addresses})


@router.get("/sync")
def sync_console(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from datetime import datetime as _dt
    from ..services import backups, node
    from ..services.sync_client import waiting
    _sync_open(user)
    problems = db.execute(select(MergeLog).where(MergeLog.status == "rejected")
                          .order_by(MergeLog.id.desc()).limit(30)).scalars().all()
    ctx = {"user": user, "page_title": "Sync", "node": node.status(), "problems": problems,
           "backup": backups.last(), "backup_extra": backups.extra_folder(), "now": _dt.utcnow()}
    if node.is_shop():
        ctx["waiting"] = waiting(db)
        ctx["shop"] = db.get(Shop, node.node_number())
    else:
        seen = node.seen()
        rows = []
        for s in db.execute(select(Shop).where(Shop.active == True, Shop.is_head_office == False)  # noqa: E712
                            .order_by(Shop.id)).scalars():
            st = seen.get(s.code)
            rows.append({"shop": s, "seen": st["at"] if st else None, "waiting": st["waiting"] if st else 0,
                         "online": bool(st and (_dt.utcnow() - st["at"]).total_seconds() < 75)})
        ctx.update(rows=rows, addresses=_addresses(request.url.port or 8001),
                   code=request.query_params.get("code", ""), code_shop=request.query_params.get("shop", ""))
    return render(request, "sync.html", ctx)


@router.get("/sync/status")
def sync_status(user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services import node
    from ..services.sync_client import waiting
    st = node.status()
    return {"shop": st["shop"], "paired": st["paired"], "online": st["online"],
            "waiting": waiting(db) if st["shop"] else 0,
            "error": st.get("error") or "",
            "last_ok": st["last_ok"].isoformat() if st.get("last_ok") else None}


@router.post("/sync/run")
def sync_run(user=Depends(auth.require_user)):
    _sync_open(user)
    sync_client.sync_now()
    return redirect("/sync")


@router.post("/sync/pair-code/{shop_id}")
def sync_pair_code(shop_id: int, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    """Admin, on the main computer: a code to connect a new computer for this shop."""
    from ..routers.sync_api import new_pair_code
    from ..services import node
    if user.role != "admin":
        raise HTTPException(403, "Only an admin can connect a new computer")
    if node.is_shop():
        raise HTTPException(409, "Make the pairing code on the main computer.")
    shop = db.get(Shop, shop_id)
    if not shop or shop.is_head_office:
        raise HTTPException(404)
    code = new_pair_code(db, shop)
    db.commit()
    return redirect(f"/sync?code={code}&shop={shop.id}")


@router.post("/sync/backup-now")
def sync_backup_now(user=Depends(auth.require_user)):
    from ..services import backups
    if user.role != "admin":
        raise HTTPException(403, "Only an admin can make a backup")
    try:
        backups.make()
    except Exception as e:
        raise HTTPException(409, f"The backup could not be made: {e}")
    return redirect("/sync#backups")


@router.post("/sync/simulate-fanout")
async def simulate_fanout(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    """One-to-many dry run: what would each shop receive from HQ right now?

    Read-only — mirrors the /sync/pull filter (HQ_OWNED + assets + staff)
    without writing anything.
    """
    _sync_open(user)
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


def _may_manage_or_403(user) -> None:
    if not may_manage(user):
        raise HTTPException(403, "Only an administrator or head office can add shops or change their details")


def shops_list(db: Session):
    return db.execute(select(Shop).order_by(Shop.code)).scalars().all()


# ---------------------------------------------------------------- shops admin
@router.get("/shops")
def shops_page(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    access.require(user, "/shops")
    from ..models import Staff
    rows = [s for s in db.execute(select(Shop).order_by(Shop.code)).scalars() if may_use_shop(user, s.id)]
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
        "user": user, "rows": rows, "staff_by_shop": staff_by_shop, "may_manage": may_manage(user),
        "supplied": shop_supply.by_shop(db) if may_manage(user) else {}, "shop_kinds": shop_supply.KINDS,
        "sales_stats": sales_stats, "mode": config.mode(),
        "page_title": "Shops & Branches"})


@router.post("/shops")
async def shop_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    from ..services.shops import ensure_shop
    _may_manage_or_403(user)
    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "shop name required")
    code = (form.get("code") or "").strip().upper()
    if code and db.execute(select(Shop.id).where(func.upper(Shop.code) == code)).first():
        raise HTTPException(409, f"The code {code} already belongs to another shop. Leave it blank to get the next one.")
    try:
        is_franchise, rate = shop_supply.read_terms(form)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ensure_shop(
        db, name=name, code=code, is_franchise=is_franchise, supply_rate=rate,
        address=form.get("address", ""), phone=form.get("phone", ""),
        manager_name=(form.get("manager_name") or "").strip(),
    )
    return redirect("/shops")


@router.get("/shops/{shop_id}/edit")
def shop_edit(shop_id: int, request: Request, user=Depends(auth.require_user),
              db: Session = Depends(get_main_session)):
    _may_manage_or_403(user)
    shop = db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(404)
    return render(request, "shop_edit.html", {"user": user, "shop": shop, "kind": shop_supply.kind_of(shop),
                                              "prefix": numbering.shop_prefix(db, shop.id),
                                              "page_title": f"Edit {shop.name}"})


@router.post("/shops/{shop_id}/edit")
async def shop_update(shop_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    """Name, address, phone, GSTIN and state of a branch: printed on its
    receipts and invoices."""
    _may_manage_or_403(user)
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
    try:            # the warehouse itself buys from nobody: it has no rate
        asked = not shop.is_head_office and ("kind" in form or "supply_rate" in form)
        terms = shop_supply.read_terms(form) if asked else None
    except ValueError as e:
        raise HTTPException(400, str(e))
    with txn() as t:
        if terms:
            shop.is_franchise, shop.supply_rate = terms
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
    from ..services.barcodes import maker_code_problem
    return maker_code_problem(db, code, pid)


@router.get("/products")
def products(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session),
             added: int = 0):
    rows = db.execute(select(Product).order_by(Product.sku)).scalars().all()
    from ..services.common import stock_map
    qty = stock_map(db)
    brands = db.execute(select(Brand).where(Brand.active == True).order_by(Brand.name)).scalars().all()  # noqa: E712
    look = tax_categories.Lookup(db)
    return render(request, "products.html", {"user": user, "rows": rows, "qty": qty, "look": look,
                                             "brands": brands,
                                             "added": db.get(Product, added) if added else None,
                                             "page_title": "Products & Prices"})


@router.post("/products")
async def product_save(request: Request, user=Depends(auth.require_perm("inventory")), db: Session = Depends(get_main_session)):
    from urllib.parse import quote
    data = await bind(request, Product, ["sku", "name", "kind", "cost", "price",
                                         "tax_rate", "barcode", "min_level", "track_serial"])
    form = await request.form()
    # the page sends product_name: a box called "name" makes browsers offer people's names
    name = data["name"] = str(form.get("product_name") or data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "product name is required")
    price = float(data.get("price", 0) or 0)
    cost = float(data.get("cost", 0) or 0)
    if price < 0 or cost < 0:
        raise HTTPException(400, "cost and price cannot be negative")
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
    from ..services.barcodes import next_item_no
    try:
        data["item_no"] = next_item_no(db)
    except ValueError as e:
        raise HTTPException(409, str(e))
    if not data.get("sku"):
        # like the products brought from the old software: SKU = item number
        taken = db.execute(select(Product.id).where(Product.sku == data["item_no"])).scalar()
        n = (db.execute(select(func.count(Product.id))).scalar() or 0) + 1
        data["sku"] = f"{data.get('kind', 'item')[:3].upper()}-{n:05d}" if taken else data["item_no"]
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
    return redirect(f"/products?added={p.id}")


@router.get("/products/{pid}/edit")
def product_edit(pid: int, request: Request, user=Depends(auth.require_perm("inventory")),
                 db: Session = Depends(get_main_session)):
    p = db.get(Product, pid)
    if not p:
        raise HTTPException(404)
    brands = db.execute(select(Brand).where(Brand.active == True).order_by(Brand.name)).scalars().all()  # noqa: E712
    cats = db.execute(select(Category).where(Category.active == True).order_by(Category.name)).scalars().all()  # noqa: E712
    look = tax_categories.Lookup(db)
    # every purchase order brings its own barcode: the same item bought again is a product of its own
    from ..models import PurchaseOrder
    root = p.lot_of_id or p.id
    lots = db.execute(select(Product).where(or_(Product.id == root, Product.lot_of_id == root))
                      .order_by(Product.id)).scalars().all()
    po_no = dict(db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(
        PurchaseOrder.id.in_([x.lot_po_id for x in lots if x.lot_po_id]))).all())
    return render(request, "product_edit.html", {
        "user": user, "p": p, "brands": brands, "cats": cats,
        "lots": [{"p": x, "po": po_no.get(x.lot_po_id, "")} for x in lots] if len(lots) > 1 else [],
        "photos": db.execute(select(ProductPhoto).where(ProductPhoto.product_id == pid)
                             .order_by(ProductPhoto.id)).scalars().all(),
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
    name = str(form.get("product_name") or form.get("name") or "").strip()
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
    if form.get("asks_in_app"):          # sent by the page that has the box
        p.in_app = form.get("in_app") in ("on", "true", "1")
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
