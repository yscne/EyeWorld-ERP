"""Barcode label settings and label printing."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from .. import auth
from ..db import get_main_session
from ..models import GRN, GRNLine, Product, Shop, StockMove, Supplier, Transfer, TransferLine
from ..services import labels, tags, purchase_entry
from ..services.barcodes import code_for
from ..web import current_shop_id, redirect, render, stock_shops

router = APIRouter()
MAX_LABELS = 5000


def _require_stock(user=Depends(auth.require_user)):
    if not auth.has_perm(user, "inventory"):
        raise HTTPException(403)
    return user


def _may_edit(user, shop_id: int | None) -> bool:
    """Admins edit everything; managers edit their shop, and the company
    default only when they are not tied to one shop."""
    if user.role == "admin":
        return True
    if user.role != "manager":
        return False
    if shop_id is None:
        return not user.shop_id
    return not user.shop_id or user.shop_id == shop_id


def _company() -> str:
    from ..services import company
    return company.company().get("trade_name") or ""


def _shop_arg(raw, shops) -> int | None:
    """0 / blank = the company default."""
    try:
        sid = int(raw or 0)
    except (TypeError, ValueError):
        sid = 0
    if not sid:
        return None
    if sid not in {s.id for s in shops}:
        raise HTTPException(403, "Your account cannot use that shop.")
    return sid


def _form_dict(form) -> dict:
    out = {k: form.get(k) for k in form.keys()}
    out["fields"] = form.getlist("fields")
    if form.get("has_tag") == "1":      # nothing ticked means nothing, not the default
        out["tag_front"], out["tag_back"] = form.getlist("tag_front"), form.getlist("tag_back")
    out["show_number"] = form.get("show_number") in ("1", "on", "true")
    return out


def _sample(db: Session, code: str = "") -> Product | None:
    if code:
        from ..services.barcodes import resolve
        hit = resolve(db, code)
        if hit is not None and hit.product is not None:
            return hit.product
    stocked = select(StockMove.product_id).group_by(StockMove.product_id).having(func.sum(StockMove.qty) > 0)
    return (db.execute(select(Product).where(Product.id.in_(stocked), Product.price > 0).order_by(Product.id)).scalars().first()
            or db.execute(select(Product).order_by(Product.id)).scalars().first())


def _qty(q: float):
    q = round(float(q), 2)
    return int(q) if q == int(q) else q


class _Demo:
    """Shown in the preview before any product exists."""
    sku = barcode = "RB-3025-BLK"
    name, kind, price, tax_rate, hsn_code, size, colour = "Aviator Classic", "frame", 4380.0, 0.05, "90031100", "58-14-135", "Black"
    model = "RB3025"
    category = brand = None


# ----------------------------------------------------------------- settings
@router.get("/inventory/labels/settings")
def settings_page(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    shops = stock_shops(db, user)
    raw = request.query_params.get("shop")
    shop_id = _shop_arg(raw if raw is not None else (current_shop_id(request, shops) if user.shop_id else 0), shops)
    s, source = labels.load(db, shop_id)
    sample = _sample(db)
    return render(request, "label_settings.html", {
        "user": user, "shops": shops, "shop_id": shop_id or 0, "s": s, "source": source,
        "can_edit": _may_edit(user, shop_id), "fields": labels.FIELDS, "tag_fields": tags.FIELDS, "presets": labels.PRESETS,
        "sticker": labels.STICKER,
        "prefixes": labels.PRICE_PREFIXES, "sample_code": sample.sku if sample else "",
        "saved": request.query_params.get("saved") == "1",
        "page_title": "Barcode & Label Settings"})


@router.post("/inventory/labels/settings")
async def settings_save(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    form = await request.form()
    shop_id = _shop_arg(form.get("shop"), stock_shops(db, user))
    if not _may_edit(user, shop_id):
        raise HTTPException(403, "Only an administrator or the shop's manager can change label settings.")
    labels.save(db, shop_id, _form_dict(form))
    db.commit()
    return redirect(f"/inventory/labels/settings?shop={shop_id or 0}&saved=1")


@router.post("/inventory/labels/settings/reset")
async def settings_reset(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    form = await request.form()
    shop_id = _shop_arg(form.get("shop"), stock_shops(db, user))
    if shop_id is None or not _may_edit(user, shop_id):
        raise HTTPException(403)
    labels.reset(db, shop_id)
    db.commit()
    return redirect(f"/inventory/labels/settings?shop={shop_id}&saved=1")


@router.post("/inventory/labels/settings/preview")
async def settings_preview(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    form = await request.form()
    shops = stock_shops(db, user)
    shop_id = _shop_arg(form.get("shop"), shops)
    s = labels.clean(_form_dict(form))
    product = _sample(db, (form.get("sample") or "").strip()) or _Demo()
    shop = next((x for x in shops if x.id == shop_id), shops[0] if shops else None)
    branch = shop.name if shop else ""
    if s["layout"] == "tag":
        try:
            tag = tags.build(product, s, company=_company(), branch=branch, value=code_for(shop, product),
                             vendor=tags.vendor_codes(db, [getattr(product, "id", 0)]).get(getattr(product, "id", 0), ""))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return {"html": tags.preview_html([(tag, 1)], s), "tag": True, "doc_w": tags.VIEW_W, "cols": 1, "rows": 1,
                "per_sheet": 1, "adjusted": False, "notes": tag["notes"], "symbology": tag["symbology"],
                "product": f"{product.sku} · {product.name}", "size": f"{s['tag_w']:g} × {s['tag_h']:g} mm"}
    try:
        lab = labels.label(product, s, company=_company(), branch=branch, value=code_for(shop, product))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    g = labels.fit(s)
    return {"html": labels.single_label_html(lab, s), "cols": g["cols"], "rows": g["rows"],
            "per_sheet": g["per_sheet"], "adjusted": g["adjusted"], "notes": lab["notes"],
            "symbology": lab["symbology"], "product": f"{product.sku} · {product.name}",
            "size": f"{s['label_w']:g} × {s['label_h']:g} mm"}


# ----------------------------------------------------------------- printing
@router.get("/inventory/labels")
def print_page(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    shops = stock_shops(db, user)
    qp = request.query_params
    shop_id = _shop_arg(qp.get("shop") or current_shop_id(request, shops), shops) or shops[0].id
    source = qp.get("source") if qp.get("source") in ("stock", "all", "grn", "transfer", "po") else "stock"
    here = db.get(Shop, shop_id)
    stock = dict(db.execute(select(StockMove.product_id, func.sum(StockMove.qty))
                            .where(StockMove.shop_id == shop_id).group_by(StockMove.product_id)).all())
    grns = db.execute(select(GRN.id, GRN.number, GRN.received_date, Supplier.name)
                      .join(Supplier, Supplier.id == GRN.supplier_id, isouter=True)
                      .where(GRN.shop_id == shop_id).order_by(GRN.id.desc()).limit(100)).all()
    grn_id = int(qp.get("grn") or (grns[0][0] if grns else 0)) if source == "grn" else 0
    # transfers received into this shop: their goods get this shop's labels
    transfers = db.execute(select(Transfer.id, Transfer.number, Transfer.received_at, Shop.name)
                           .join(Shop, Shop.id == Transfer.from_shop, isouter=True)
                           .where(Transfer.to_shop == shop_id, Transfer.status == "received")
                           .order_by(Transfer.id.desc()).limit(100)).all()
    transfer_id = int(qp.get("transfer") or (transfers[0][0] if transfers else 0)) if source == "transfer" else 0
    copies: dict[int, float] = {}
    orders = purchase_entry.available(db, shop_id) if source == "po" else []
    po_number = (qp.get("po") or "").strip().upper() if source == "po" else ""
    if source == "po":
        order = next((p for p in orders if p.number == po_number), None)
        if order:
            copies = purchase_entry.quantities(db, order)
    elif source == "transfer":
        for pid, qty in db.execute(select(TransferLine.product_id, func.sum(TransferLine.qty))
                                   .where(TransferLine.transfer_id == transfer_id)
                                   .group_by(TransferLine.product_id)):
            copies[pid] = qty
    elif source == "grn":
        for pid, qty in db.execute(select(GRNLine.product_id, func.sum(GRNLine.qty))
                                   .where(GRNLine.grn_id == grn_id).group_by(GRNLine.product_id)):
            copies[pid] = qty
    elif source == "stock":
        copies = {pid: q for pid, q in stock.items() if (q or 0) > 0}
    q = select(Product).options(joinedload(Product.brand), joinedload(Product.category)).order_by(Product.sku)
    if source != "po":
        q = q.where(Product.active)
    if source != "all":
        q = q.where(Product.id.in_(list(copies) or [0]))
    rows = []
    for p in db.execute(q).scalars():
        rows.append({"id": p.id, "code": p.sku, "barcode": code_for(here, p), "name": p.name,
                     "brand": p.brand.name if p.brand else "", "cat": p.category.name if p.category else "",
                     "stock": _qty(stock.get(p.id, 0) or 0),
                     "copies": max(1, int(round(copies.get(p.id, 1) or 1)))})
    s, source_of = labels.load(db, shop_id)
    per = {"setting": labels.fit(s)["per_sheet"]}
    per.update({k: labels.fit(labels.clean(s | {"layout": k}))["per_sheet"] for k in (*labels.PRESETS, "tag")})
    return render(request, "label_print.html", {
        "user": user, "shops": shops, "shop_id": shop_id, "source": source, "grns": grns, "grn_id": grn_id,
        "transfers": transfers, "transfer_id": transfer_id, "orders": orders, "po_number": po_number,
        "rows": rows, "presets": labels.PRESETS, "s": s, "fit": labels.fit(s), "settings_source": source_of, "per": per,
        "view_w": tags.VIEW_W,
        "max_labels": MAX_LABELS, "page_title": "Generate Barcode Labels"})


def _dpi(raw, s: dict) -> dict:
    """The settings with the label printer's own sharpness, which the Windows app reads from its driver."""
    try:
        dpi = int(raw or 0)
    except ValueError:
        dpi = 0
    return s | {"tag_dpi": dpi} if 150 <= dpi <= 1200 else s


def _page(raw) -> int:
    try:
        return max(1, int(raw or 1))
    except ValueError:
        return 1


def _chosen(form, user, db: Session, layout: str) -> tuple[list[tuple], dict, str]:
    """(labels with their copies, settings, title) for the products picked on the label page."""
    shops = stock_shops(db, user)
    shop_id = _shop_arg(form.get("shop_id"), shops) or shops[0].id
    try:
        wanted = json.loads(form.get("items") or "[]")
        wanted = {int(i["id"]): max(0, min(int(i.get("copies", 1)), MAX_LABELS)) for i in wanted}
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "The label list could not be read. Reload the page and pick the products again.")
    if sum(wanted.values()) > MAX_LABELS:
        raise HTTPException(400, f"Print at most {MAX_LABELS} labels at a time.")
    s, _ = labels.load(db, shop_id)
    if layout in labels.PRESETS or layout == "tag":
        s = labels.clean(s | {"layout": layout})
    s = _dpi(form.get("dpi"), s)
    shop = db.get(Shop, shop_id)
    company = _company()
    query = select(Product).options(joinedload(Product.brand), joinedload(Product.category)).where(Product.id.in_(wanted.keys()))
    products = {p.id: p for p in db.scalars(query)}
    items = []
    draw = labels.label
    if s["layout"] == "tag":
        vendors = tags.vendor_codes(db, products)

        def draw(p, s, **kw):
            return tags.build(p, s, vendor=vendors.get(p.id, ""), **kw)
    for pid, n in wanted.items():
        if pid in products and n:
            try:
                items.append((draw(products[pid], s, company=company, branch=shop.name if shop else "",
                                   value=code_for(shop, products[pid])), n))
            except ValueError as e:
                raise HTTPException(400, f"{products[pid].sku}: {e}")
    return items, s, f"Barcode labels — {shop.name if shop else ''}"


def _calibrated(s, params):
    """Only browser pages use these offsets. The Windows app has its own calibration."""
    def shift(key):
        try:
            return max(-3, min(3, int(params.get(key, 0)))) / 4
        except (TypeError, ValueError):
            return 0
    return s | {"browser_shift": (shift("tx"), shift("ty"))}


def _tag_pdf(pictures, s, title):
    return Response(tags.pages_pdf(pictures, s, title), media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="stickers.pdf"', "Cache-Control": "no-store"})


def _browser_tags(items, s, title, page):
    if page:
        return HTMLResponse(tags.preview_html(items, s, page))
    if not items:
        raise HTTPException(400, "Select at least one sticker to print.")
    return _tag_pdf(((tags.picture(tag, s), n) for tag, n in items), s, title)


@router.post("/inventory/labels/sheets")
async def sheets(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    """The labels as a page: the preview, A4 label sheets, or tags printed from a web browser."""
    # Large print batches should not hold up other requests on the event loop.
    return await run_in_threadpool(_sheets, await request.form(), user, db)


def _sheets(form, user, db):
    items, s, title = _chosen(form, user, db, form.get("layout") or "setting")
    preview = form.get("preview") == "1"
    page = _page(form.get("page")) if preview else 0
    if s["layout"] == "tag":
        return _browser_tags(items, _calibrated(s, form), title, page)
    start = min(_page(form.get("start")), labels.fit(s)["per_sheet"])
    return HTMLResponse(labels.sheets_html(items, s, start=start, auto_print=not preview, only_page=page, title=title))


@router.post("/inventory/labels/tags")
async def tag_job(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    """The same tags as dots. The Windows app puts them on the label printer (static/js/tag-print.js)."""
    return await run_in_threadpool(_tag_job, await request.form(), user, db)


def _tag_job(form, user, db):
    items, s, title = _chosen(form, user, db, "tag")
    return tags.job([(tags.picture(tag, s), n) for tag, n in items], s, title)


@router.get("/inventory/labels/trial")
def trial_tag(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    """One sticker with a frame, to see where the label printer puts the print. out=print: for a web browser."""
    shop_id = _shop_arg(request.query_params.get("shop"), stock_shops(db, user))
    s = _dpi(request.query_params.get("dpi"), labels.load(db, shop_id)[0])
    if request.query_params.get("out") == "print":
        s = _calibrated(s, request.query_params)
        return _tag_pdf([(tags.trial_picture(s), 1)], s, "Test sticker")
    return tags.job([(tags.trial_picture(s), 1)], s, "Test sticker")


# ------------------------------------------------------------ custom lenses
class _Lens:
    """A custom lens on a label: its own code and the order number, nothing else."""
    name = brand = category = kind = hsn_code = size = colour = model = barcode = item_no = ""
    price = tax_rate = 0.0

    def __init__(self, order_no: str):
        self.sku = order_no


@router.get("/inventory/labels/lens")
def lens_labels(request: Request, user=Depends(_require_stock), db: Session = Depends(get_main_session)):
    """Labels for the packets of custom lenses: of one purchase order (as it
    reaches head office) or one sales order (a reprint).

    out: nothing = the page, preview = tag or sheet number `page`, tags = dots for
    the Windows app, print = a page that a web browser prints."""
    from ..models import LensCode, POLine, PurchaseOrder, SalesOrder
    qp = request.query_params
    try:
        po_id, order_id = int(qp.get("po") or 0), int(qp.get("order") or 0)
        only = {int(x) for x in (qp.get("only") or "").split(",") if x}
    except ValueError:
        raise HTTPException(400, "Open the labels from the purchase order or the sales order.")
    stmt = select(LensCode).where(LensCode.status == "active").order_by(LensCode.order_id, LensCode.id)
    if po_id:
        po = db.get(PurchaseOrder, po_id)
        if po is None:
            raise HTTPException(404)
        stmt = stmt.where(LensCode.po_line_id.in_(select(POLine.id).where(POLine.po_id == po_id)))
        shop_id, of, back = po.shop_id, po.number, f"/purchasing/{po.id}"
    elif order_id:
        order = db.get(SalesOrder, order_id)
        if order is None:
            raise HTTPException(404)
        stmt = stmt.where(LensCode.order_id == order_id)
        shop_id, of, back = order.shop_id, order.number, f"/orders/{order.id}"
    else:
        raise HTTPException(400, "Open the labels from the purchase order or the sales order.")
    codes = list(db.execute(stmt).scalars())
    if not codes:
        raise HTTPException(404, "No custom lens barcodes to print here.")
    s, _ = labels.load(db, shop_id)
    # the code under the bars and the order number above them
    s = labels.clean(s | {"fields": ["product_code"], "show_number": True, "extra_line": "",
                          "tag_front": ["product_code"], "tag_back": ["shop_name", "product_code"]})
    s = _dpi(qp.get("dpi"), s)
    numbers = {o.id: o.number for o in db.execute(select(SalesOrder).where(
        SalesOrder.id.in_({c.order_id for c in codes if c.order_id}))).scalars()}
    out, title, tag = qp.get("out") or "", f"Lens labels — {of}", s["layout"] == "tag"
    if not out:
        names = dict(db.execute(select(Product.id, Product.name).where(Product.id.in_({c.product_id for c in codes}))).all())
        return render(request, "label_lens.html", {
            "user": user, "s": s, "shop_id": shop_id, "of": of, "back": back, "view_w": tags.VIEW_W,
            "query": f"po={po_id}" if po_id else f"order={order_id}", "per": labels.fit(s)["per_sheet"],
            "codes": [{"id": c.id, "code": c.code, "order": numbers.get(c.order_id, ""), "lens": names.get(c.product_id, "")} for c in codes],
            "page_title": "Lens labels"})
    shop = db.get(Shop, shop_id)
    draw = tags.build if tag else labels.label
    items = [(draw(_Lens(numbers.get(c.order_id, "")), s, company=_company(),
                   branch=shop.name if shop else "", value=c.code), 1) for c in codes if not only or c.id in only]
    if out == "tags":
        return tags.job([(tags.picture(t, s), n) for t, n in items], s, title)
    page = _page(qp.get("page")) if out == "preview" else 0
    if tag:
        return _browser_tags(items, _calibrated(s, qp), title, page)
    return HTMLResponse(labels.sheets_html(items, s, auto_print=not page, only_page=page, title=title))
