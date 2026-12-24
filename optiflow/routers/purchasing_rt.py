"""Purchasing: POs, GRNs, suppliers, payables."""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import (GRN, GRNLine, POLine, PurchaseOrder, Payable, Product,
                      Shop, Staff, Supplier, PurchaseInvoice, PurchaseInvoiceLine,
                      Category, User)
from ..services import purchasing as purch_svc, purchase_entry, tax_categories
from ..web import (render, redirect, bind, posted_shop_id, require_shop,
                   shop_context, parse_lines_json as web_parse_lines)

router = APIRouter()


@router.get("/purchasing")
def po_list(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    if not auth.has_perm(user, "purchasing") and user.role != "admin":
        raise HTTPException(403)
    rows = db.execute(select(PurchaseOrder).order_by(PurchaseOrder.id.desc()).limit(100)).scalars().all()
    sup = {s.id: s for s in db.execute(select(Supplier)).scalars()}
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    po_lines: dict[int, list[POLine]] = {}
    for ln in db.execute(select(POLine).where(POLine.po_id.in_([po.id for po in rows]))
                         .order_by(POLine.id)).scalars():
        po_lines.setdefault(ln.po_id, []).append(ln)
    pids = {ln.product_id for lns in po_lines.values() for ln in lns}
    products = {p.id: p for p in db.execute(
        select(Product).where(Product.id.in_(pids))).scalars()}
    return render(request, "purchase_orders.html", {"user": user, "rows": rows, "sup": sup,
                                                    "shops": shops, "po_lines": po_lines,
                                                    "products": products,
                                                    "page_title": "Purchase Orders"})


@router.get("/purchasing/next-number")
def next_purchase_number(prefix: str, invoice: bool = False, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    try:
        return {"number": purchase_entry.number(db, PurchaseInvoice if invoice else PurchaseOrder, prefix)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/purchasing/new")
def po_new(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    products = db.scalars(select(Product).where(Product.active, Product.kind != "service").order_by(Product.name)).all()
    suppliers = db.execute(select(Supplier).where(Supplier.active == True)).scalars().all()  # noqa: E712
    return render(request, "po_new.html", {"user": user, **purchase_entry.context(db, PurchaseOrder, products),
                                           **shop_context(request, db, user, stock=True),
                                           "suppliers": suppliers, "page_title": "New Purchase Order"})


@router.post("/purchasing/new")
async def po_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    form = await request.form()
    lines = web_parse_lines(form.get("lines"))
    if not lines:
        raise HTTPException(400, "no lines — add at least one product")
    try:
        made = purchase_entry.resolve_lines(db, lines)
        brought = purchase_entry.assign_lots(db, lines, made)
        code = purchase_entry.prefix(db, PurchaseOrder, form.get("prefix"))
    except (TypeError, ValueError, OverflowError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    raw_sup = str(form.get("supplier_id") or "")
    if not raw_sup.isdigit() or not db.get(Supplier, int(raw_sup)):
        raise HTTPException(400, "pick the supplier to order from")
    po = purch_svc.create_po(
        db, shop_id=posted_shop_id(request, db, user, form.get("shop_id"), stock=True), supplier_id=int(raw_sup),
        user_id=user.id, lines=lines, prefix=code, note=form.get("note", ""),
    )
    purchase_entry.set_lot_po(db, brought, po)
    from ..services import notices
    notices.po_sent(db, po, None, user.id)
    db.commit()
    return redirect(f"/purchasing/{po.id}")


def _po_numbers(db, rows):
    ids = {r.po_id for r in rows if r.po_id}
    return dict(db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(PurchaseOrder.id.in_(ids))).all())


@router.get("/purchasing/grns")
def grn_list(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(GRN).order_by(GRN.id.desc()).limit(100)).scalars().all()
    sups = {s.id: s for s in db.execute(select(Supplier)).scalars()}
    shops = {s.id: s for s in db.execute(select(Shop)).scalars()}
    # just received: offer the labels
    raw = request.query_params.get("received") or ""
    received = db.get(GRN, int(raw)) if raw.isdigit() else None
    lens_po = None
    if received is not None and received.po_id:
        from ..services.barcodes import lens_codes_of
        if any(c.status == "active" for cs in lens_codes_of(db, po_id=received.po_id).values() for c in cs):
            lens_po = received.po_id
    return render(request, "grns.html", {"user": user, "rows": rows, "sups": sups, "shops": shops,
                                         "received": received, "lens_po": lens_po, "po_numbers": _po_numbers(db, rows),
                                         "page_title": "Goods Receipts"})


@router.get("/purchasing/grn/{po_id}")
def grn_form(po_id: int, request: Request,
             user: User = Depends(auth.require_perm("purchasing")),
             db: Session = Depends(get_main_session)):
    po = db.get(PurchaseOrder, po_id)
    if not po:
        raise HTTPException(404)
    require_shop(user, po.shop_id or 1)
    if po.status in ("draft", "cancelled"):
        raise HTTPException(409, f"This purchase order is {po.status}: nothing is due on it.")
    # One row per product: a PO raised from a sales order can list the same
    # product on several lines (e.g. a left and a right lens).
    lines: dict[int, dict] = {}
    for pl in db.execute(select(POLine).where(POLine.po_id == po_id)
                         .order_by(POLine.id)).scalars():
        row = lines.setdefault(pl.product_id, {
            "product_id": pl.product_id, "qty": 0.0, "received_qty": 0.0, "value": 0.0})
        row["qty"] += pl.qty
        row["received_qty"] += pl.received_qty
        row["value"] += pl.qty * pl.unit_cost
    for row in lines.values():
        row["unit_cost"] = round(row["value"] / row["qty"], 2) if row["qty"] else 0.0
        row["pending"] = max(row["qty"] - row["received_qty"], 0.0)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    purchasers = db.execute(
        select(Staff).where(Staff.active == True,  # noqa: E712
                            Staff.role.in_(["purchaser", "manager"]))
        .order_by(Staff.name)).scalars().all()
    return render(request, "grn_new.html", {"user": user, "po": po, "lines": list(lines.values()),
                                            "supplier": db.get(Supplier, po.supplier_id),
                                            "shop": db.get(Shop, po.shop_id or 1),
                                            "products": products, "purchasers": purchasers,
                                            "page_title": "Receive Goods"})


@router.post("/purchasing/grn/{po_id}")
async def grn_post(po_id: int, request: Request,
                   user: User = Depends(auth.require_perm("purchasing")),
                   db: Session = Depends(get_main_session)):
    form = await request.form()
    lines = web_parse_lines(form.get("lines"))
    if not lines:
        raise HTTPException(400, "no lines — add at least one product with a received quantity")
    for ln in lines:
        if not isinstance(ln, dict) or not ln.get("product_id"):
            raise HTTPException(400, "a line is missing its product — pick a product on every line")
        if not db.get(Product, int(ln.get("product_id", 0) or 0)):
            raise HTTPException(400, "product on a line no longer exists — remove the line and pick again")
        try:
            if float(ln.get("qty", 0) or 0) <= 0:
                raise HTTPException(400, "received quantity must be greater than zero on every line")
        except (TypeError, ValueError):
            raise HTTPException(400, "received quantity must be numeric — please re-enter it")
    po = db.get(PurchaseOrder, po_id)
    if po:
        shop_id = po.shop_id or 1
        require_shop(user, shop_id)
    else:
        shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
    try:
        grn = purch_svc.receive_grn(
            db, po_id=po_id or None, supplier_id=po.supplier_id if po else int(form.get("supplier_id", 1)),
            shop_id=shop_id, lines=lines, landed_cost=float(form.get("landed", 0) or 0),
            note=form.get("note", ""), purchaser_id=form.get("purchaser_id") or None,
        )
        if po:   # a shop's stock request ordered on this PO is done once all of it is in
            from ..services.stock_requests import po_received
            po_received(db, po)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    # the goods are in: offer their labels, with this shop's barcodes
    return redirect(f"/purchasing/grns?received={grn.id}")


# ------------------------------------------------------------------ purchase invoices
# NOTE: these MUST stay registered before the /purchasing/{po_id} wildcard route.

@router.get("/purchasing/invoices")
def invoice_register(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session),
                     status: str = "", supplier_id: int = 0):
    q = select(PurchaseInvoice).order_by(PurchaseInvoice.id.desc()).limit(200)
    if status:
        q = q.where(PurchaseInvoice.status == status)
    if supplier_id:
        q = q.where(PurchaseInvoice.supplier_id == supplier_id)
    rows = db.execute(q).scalars().all()
    sups = {s.id: s for s in db.execute(select(Supplier)).scalars()}
    totals = {
        "billed": round(sum(r.total for r in rows if r.status != "cancelled"), 2),
        "paid": round(sum(r.amount_paid for r in rows if r.status != "cancelled"), 2),
        "outstanding": round(sum(r.total - r.amount_paid for r in rows
                                 if r.status not in ("cancelled", "paid")), 2),
        "mismatched": sum(1 for r in rows
                          if r.match_status in ("qty_var", "price_var")
                          and r.status != "cancelled"),
    }
    return render(request, "purchase_invoices.html",
                  {"user": user, "rows": rows, "sups": sups, "totals": totals,
                   "f_status": status, "f_supplier": supplier_id, "po_numbers": _po_numbers(db, rows),
                   "page_title": "Purchase Invoices"})


@router.get("/purchasing/invoices/new")
def invoice_new(request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session),
                grn_id: int = 0, po_id: int = 0):
    products = db.execute(select(Product).where(Product.active == True)
                          .order_by(Product.name)).scalars().all()  # noqa: E712
    suppliers = db.execute(select(Supplier).where(Supplier.active == True)).scalars().all()  # noqa: E712
    # PO picker: orders still awaiting full billing (submitted / partial)
    stmt = select(PurchaseOrder).where(PurchaseOrder.status.in_(("submitted", "partial")))
    if user.shop_id:
        stmt = stmt.where(PurchaseOrder.shop_id == user.shop_id)
    open_pos = db.execute(stmt.order_by(PurchaseOrder.id.desc()).limit(50)).scalars().all()
    grn = db.get(GRN, grn_id) if grn_id else None
    po = db.get(PurchaseOrder, po_id) if po_id else None
    if grn and grn.po_id:
        po = db.get(PurchaseOrder, grn.po_id)
    source = grn or po
    if source:
        require_shop(user, source.shop_id or 1)
    def po_rows(order):
        rows = db.scalars(select(POLine).where(POLine.po_id == order.id)).all()
        return [{**json.loads(pl.details or "{}"), "product_id": pl.product_id,
                 "qty": pl.qty - pl.received_qty if order.status == "partial" else pl.qty,
                 "unit_cost": pl.unit_cost} for pl in rows
                if order.status != "partial" or pl.qty > pl.received_qty]

    prefill = []
    if grn:
        glines = db.execute(select(GRNLine).where(GRNLine.grn_id == grn.id)).scalars().all()
        # A receipt groups duplicate SKUs. Copy specifications only when unambiguous.
        specs = {}
        if po:
            for pl in db.scalars(select(POLine).where(POLine.po_id == po.id)):
                specs[pl.product_id] = {} if pl.product_id in specs else json.loads(pl.details or "{}")
        prefill = [{**specs.get(g.product_id, {}), "product_id": g.product_id, "qty": g.qty, "unit_cost": g.unit_cost}
                   for g in glines]
    elif po:
        prefill = po_rows(po)
    # PO picker data: picking a PO in the dropdown loads its lines client-side
    # and pins the supplier — same remaining-qty rule as the ?po_id prefill.
    po_data: dict = {}
    for p in open_pos:
        po_data[str(p.id)] = {"supplier_id": p.supplier_id, "shop_id": p.shop_id or 1, "lines": po_rows(p)}
    need = {r["product_id"] for group in [prefill, *(p["lines"] for p in po_data.values())] for r in group}
    missing = need - {p.id for p in products}
    if missing:
        products.extend(db.scalars(select(Product).where(Product.id.in_(missing))).all())
    return render(request, "purchase_invoice_new.html",
                  {"user": user, **purchase_entry.context(db, PurchaseInvoice, products), "suppliers": suppliers,
                   "open_pos": open_pos, "grn": grn, "po": po, "prefill": prefill,
                   "po_data": po_data, **shop_context(request, db, user, "pinvForm", stock=True),
                   "source_shop": db.get(Shop, source.shop_id or 1) if source else None,
                   "page_title": "New Purchase Invoice"})


@router.post("/purchasing/invoices/new")
async def invoice_create(request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    form = await request.form()
    lines = web_parse_lines(form.get("lines"))
    if not lines:
        raise HTTPException(400, "no lines — add at least one product")
    try:
        purchase_entry.resolve_lines(db, lines, invoice=True)
        code = purchase_entry.prefix(db, PurchaseInvoice, form.get("prefix"))
    except (TypeError, ValueError, OverflowError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    # enrich from product master (brand/model/colour/size) when blank
    for ln in lines:
        p = db.get(Product, int(ln.get("product_id", 0) or 0))
        if p:
            ln["brand"] = ln.get("brand") or (p.brand.name if p.brand else "")
            ln["barcode"] = ln.get("barcode") or p.barcode
            ln["model"] = ln.get("model") or p.model
            ln["colour"] = ln.get("colour") or p.colour
            ln["size"] = ln.get("size") or p.size
    # book the bill to the shop that received (or ordered) the goods
    po_id = int(form.get("po_id", 0) or 0) or None
    grn_id = int(form.get("grn_id", 0) or 0) or None
    source = (db.get(GRN, grn_id) if grn_id else None) or (db.get(PurchaseOrder, po_id) if po_id else None)
    if source:
        shop_id = source.shop_id or 1
        require_shop(user, shop_id)
    else:
        shop_id = posted_shop_id(request, db, user, form.get("shop_id"), stock=True)
    try:
        inv = purch_svc.create_purchase_invoice(
            db, shop_id=shop_id,
            supplier_id=int(form.get("supplier_id", 0) or 0),
            user_id=user.id, lines=lines, prefix=code,
            supplier_inv_no=(form.get("supplier_inv_no") or "").strip(),
            supplier_inv_date=form.get("supplier_inv_date") or None,
            due_date=form.get("due_date") or None,
            po_id=po_id, grn_id=grn_id,
            discount=float(form.get("discount", 0) or 0),
            charges=float(form.get("charges", 0) or 0),
            note=form.get("note", ""),
            purchase_mode=form.get("purchase_mode", "credit"),
        )
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return redirect(f"/purchasing/invoices/{inv.id}")


@router.get("/purchasing/invoices/{inv_id}")
def invoice_view(inv_id: int, request: Request, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    inv = db.get(PurchaseInvoice, inv_id)
    if not inv:
        raise HTTPException(404)
    lines = db.execute(select(PurchaseInvoiceLine)
                       .where(PurchaseInvoiceLine.invoice_id == inv_id)).scalars().all()
    supplier = db.get(Supplier, inv.supplier_id)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    from ..models import JournalEntry
    journals = db.execute(select(JournalEntry)
                          .where(JournalEntry.ref_type == "purchase_invoice",
                                 JournalEntry.ref_id == inv_id)
                          .order_by(JournalEntry.id)).scalars().all()
    payable = db.execute(select(Payable).where(Payable.invoice_id == inv_id)
                         .limit(1)).scalars().first()
    return render(request, "purchase_invoice_view.html",
                  {"user": user, "inv": inv, "lines": lines, "supplier": supplier,
                   "po_number": _po_numbers(db, [inv]).get(inv.po_id), "hsn": tax_categories.Lookup(db).hsn,
                   "products": products, "journals": journals, "payable": payable,
                   "shop": db.get(Shop, inv.shop_id),
                   "page_title": inv.number})


@router.get("/purchasing/invoices/{inv_id}/print")
def invoice_print(inv_id: int, request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    """Paper-style purchase invoice (A4, Tally-like) matching the sample print."""
    inv = db.get(PurchaseInvoice, inv_id)
    if not inv:
        raise HTTPException(404)
    lines = db.execute(select(PurchaseInvoiceLine)
                       .where(PurchaseInvoiceLine.invoice_id == inv_id)
                       .order_by(PurchaseInvoiceLine.id)).scalars().all()
    supplier = db.get(Supplier, inv.supplier_id)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    cats = {c.id: c for c in db.execute(select(Category)).scalars()}
    look = tax_categories.Lookup(db)
    rows = []
    for i, l in enumerate(lines, 1):
        p = products.get(l.product_id)
        cat = cats.get(p.category_id) if p else None
        parent = cats.get(cat.parent_id) if cat and cat.parent_id else None
        rows.append({"no": i, "l": l, "product": p, "hsn": l.hsn_code or look.hsn(p),
                     "category": (parent.name + " / " + cat.name) if parent
                                 else (cat.name if cat else ""),
                     "desc": " ".join(x for x in (l.brand, l.model, l.colour, l.size)
                                      if x)})
    from ..config import app_identity
    return render(request, "purchase_invoice_print.html",
                  {"user": user, "inv": inv, "rows": rows, "supplier": supplier,
                   "identity": app_identity(), "po_number": _po_numbers(db, [inv]).get(inv.po_id),
                   "page_title": f"Print {inv.number}"})


@router.get("/purchasing/invoices/{inv_id}/export.{fmt}")
def invoice_export(inv_id: int, fmt: str, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    inv = db.get(PurchaseInvoice, inv_id)
    if not inv:
        raise HTTPException(404)
    from .accounting_rt import _file_response
    lines = db.execute(select(PurchaseInvoiceLine)
                       .where(PurchaseInvoiceLine.invoice_id == inv_id)
                       .order_by(PurchaseInvoiceLine.id)).scalars().all()
    supplier = db.get(Supplier, inv.supplier_id)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    headers = ["SNo", "Particulars", "Brand", "Model", "Colour", "Size", "Barcode",
               "HSN", "Eye", "SPH", "Cyl", "Axis", "+Add", "GST%", "Discount%",
               "Unit", "Rate", "Gross Value"]
    table = []
    look = tax_categories.Lookup(db)
    for i, l in enumerate(lines, 1):
        p = products.get(l.product_id)
        table.append([i, l.particulars or (p.name if p else ""), l.brand, l.model,
                      l.colour, l.size, l.barcode, l.hsn_code or look.hsn(p), l.rx_eye,
                      l.rx_sph if l.rx_sph is not None else "", l.rx_cyl if l.rx_cyl is not None else "",
                      l.rx_axis if l.rx_axis is not None else "", l.rx_add if l.rx_add is not None else "",
                      l.tax_rate, l.discount, l.qty, round(l.unit_cost, 2),
                      round(l.qty * l.unit_cost, 2)])
    totals = [["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "Total units",
               round(sum(l.qty for l in lines), 2), ""],
              ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "Gross value",
               round(inv.goods_total, 2), ""],
              ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "Discount", round(inv.discount, 2), ""],
              ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "Tax", round(inv.tax_amount, 2), ""],
              ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "Charges", round(inv.charges, 2), ""],
              ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "GRAND TOTAL", round(inv.total, 2), ""]]
    period = (f"{inv.number} · {supplier.name if supplier else inv.supplier_id} · "
              f"{inv.supplier_inv_date.strftime('%d/%m/%Y') if inv.supplier_inv_date else ''}")
    resp = _file_response(fmt, f"Purchase Invoice {inv.number}", period, user,
                          {f"PI {inv.number}": (headers, table + totals)},
                          f"purchase_invoice_{inv.number.replace('/', '-')}")
    return resp


def _require_invoice_shop(db: Session, user, inv_id: int) -> None:
    inv = db.get(PurchaseInvoice, inv_id)
    if not inv:
        raise HTTPException(404)
    require_shop(user, inv.shop_id)


@router.post("/purchasing/invoices/{inv_id}/pay")
async def invoice_pay(inv_id: int, request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    _require_invoice_shop(db, user, inv_id)
    form = await request.form()
    try:
        purch_svc.pay_purchase_invoice(
            db, inv_id, float(form.get("amount", 0) or 0),
            method=form.get("method", "bank"), user_id=user.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return redirect(f"/purchasing/invoices/{inv_id}")


@router.post("/purchasing/invoices/{inv_id}/cancel")
async def invoice_cancel(inv_id: int, request: Request, user=Depends(auth.require_user),
                         db: Session = Depends(get_main_session)):
    _require_invoice_shop(db, user, inv_id)
    try:
        purch_svc.cancel_purchase_invoice(db, inv_id, user_id=user.id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return redirect(f"/purchasing/invoices/{inv_id}")


@router.get("/suppliers")
def suppliers(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    rows = db.execute(select(Supplier).order_by(Supplier.name)).scalars().all()
    return render(request, "suppliers.html", {"user": user, "rows": rows, "page_title": "Suppliers"})


@router.get("/purchasing/{po_id}")
def po_view(po_id: int, request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    po = db.get(PurchaseOrder, po_id)
    if not po:
        raise HTTPException(404)
    lines = db.execute(select(POLine).where(POLine.po_id == po_id)).scalars().all()
    supplier = db.get(Supplier, po.supplier_id)
    products = {p.id: p for p in db.execute(select(Product)).scalars()}
    # the PO's downstream documents: goods receipts and supplier invoices
    grns = db.execute(select(GRN).where(GRN.po_id == po_id)
                      .order_by(GRN.id.desc())).scalars().all()
    invoices = db.execute(select(PurchaseInvoice).where(PurchaseInvoice.po_id == po_id)
                          .order_by(PurchaseInvoice.id.desc())).scalars().all()
    from ..services.barcodes import lens_codes_of
    lens = lens_codes_of(db, po_id=po.id)
    from ..models import SalesOrderLine
    from ..services.stock_requests import lens_text
    sources = [l.source_so_line_id for l in lines if l.source_so_line_id]
    specs = {l.id: lens_text(l) for l in db.scalars(select(SalesOrderLine).where(SalesOrderLine.id.in_(sources)))}
    details = {l.id: json.loads(l.details or "{}") for l in lines}
    return render(request, "po_view.html", {"details": details, "specs": specs, "user": user, "po": po, "lines": lines,
                                            "lens": lens, "lens_active": any(c.status == "active" for cs in lens.values() for c in cs),
                                            "supplier": supplier, "products": products,
                                            "grns": grns, "invoices": invoices,
                                            "shops": {s.id: s for s in db.execute(select(Shop)).scalars()},
                                            "page_title": po.number})


@router.post("/suppliers")
async def supplier_create(request: Request, user=Depends(auth.require_user), db: Session = Depends(get_main_session)):
    data = await bind(request, Supplier, ["code", "name", "contact", "phone", "email", "payment_terms"])
    if data.get("name"):
        from ..services.sync_capture import capture, txn
        if not data.get("code"):
            n = (db.execute(select(func.count(Supplier.id))).scalar() or 0) + 1
            data["code"] = f"SUP-{n:04d}"
        sup = Supplier(**data)
        with txn() as t:
            db.add(sup)
            db.flush()
            capture(db, sup, "insert", t)
        db.commit()
    return redirect("/suppliers")
