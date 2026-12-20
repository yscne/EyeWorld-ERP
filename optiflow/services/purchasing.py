"""Purchasing: PO -> GRN -> stock + AP + accounting."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (GRN, GRNLine, POLine, PurchaseOrder, Payable,
                      Product, Serial, StockMove, TaxRate,
                      PurchaseInvoice, PurchaseInvoiceLine)
from . import accounting, purchase_entry, tax_categories
from .common import next_number, stock_map
from .numbering import next_reference
from .sync_capture import capture, txn


def create_po(session: Session, *, shop_id: int, supplier_id: int, user_id: int,
              lines: list[dict], note: str = "", expected=None, prefix=None,
              status: str = "submitted", sales_order_id: int | None = None) -> PurchaseOrder:
    """status "draft" with supplier_id 0: a back order waiting for head office
    to pick the supplier and send it."""
    with txn() as t:
        po = PurchaseOrder(
            number=purchase_entry.number(session, PurchaseOrder, prefix),
            supplier_id=supplier_id, shop_id=shop_id,
            expected_date=expected, note=note, created_by=user_id,
        )
        session.add(po)
        session.flush()
        total = 0.0
        made = []
        for ln in lines:
            p = session.get(Product, ln["product_id"])
            pl = POLine(
                po_id=po.id, product_id=ln["product_id"],
                qty=float(ln["qty"]), unit_cost=float(ln.get("unit_cost", p.cost if p else 0)),
                details=json.dumps({k: ln[k] for k in ("rx_eye", "rx_sph", "rx_cyl", "rx_axis", "rx_add",
                    "model", "colour", "size", "brand", "barcode", "hsn_code", "sales_rate")
                    if ln.get(k) not in (None, "")}),
                source_so_line_id=ln.get("source_so_line_id"),
                request_line_id=ln.get("request_line_id"),
            )
            session.add(pl)
            made.append(pl)
            total += float(ln["qty"]) * float(ln.get("unit_cost", p.cost if p else 0))
        session.flush()
        # a custom lens for a customer's order gets its barcode now, one per lens
        from .barcodes import lens_codes_for_po_line
        for pl in made:
            lens_codes_for_po_line(session, pl, t)
        po.total = round(total, 2)
        po.status = status
        if status != "draft":
            po.ref_no = next_reference(session, shop_id)
        po.sales_order_id = sales_order_id
        session.flush()
        capture(session, po, "insert", t)
    return po


def receive_grn(
    session: Session, *, po_id: int | None, supplier_id: int, shop_id: int,
    lines: list[dict], landed_cost: float = 0.0, note: str = "",
    when: datetime | None = None, purchaser_id: int | None = None,
) -> GRN:
    """lines: [{product_id, qty, unit_cost, serial?}]. Updates stock, moving
    average cost, creates serials, AP payable and journal."""
    if po_id:
        po = session.get(PurchaseOrder, po_id)
        if po and po.status in ("draft", "cancelled"):
            raise ValueError(f"purchase order {po.number} is {po.status}: nothing is due on it")
    with txn() as t:
        grn = GRN(
            number=next_number(session, GRN, "GRN"),
            po_id=po_id, supplier_id=supplier_id, shop_id=shop_id,
            received_date=when or datetime.utcnow(),
            landed_cost=landed_cost, note=note, purchaser_id=purchaser_id,
        )
        session.add(grn)
        session.flush()
        goods_total = 0.0
        stock_part: dict[int, float] = {}   # not bought for a shop's request
        for ln in lines:
            p = session.get(Product, ln["product_id"])
            qty = float(ln["qty"])
            cost = float(ln.get("unit_cost", 0.0))
            # the same product can sit on several lines of one PO
            po_lines = session.execute(
                select(POLine).where(POLine.po_id == po_id,
                                     POLine.product_id == ln["product_id"])
                .order_by(POLine.id)).scalars().all() if po_id else []
            if po_lines:
                ordered = sum(float(pl.qty or 0.0) for pl in po_lines)
                already = sum(float(pl.received_qty or 0.0) for pl in po_lines)
                if already + qty > ordered + 0.001:
                    pname = p.name if p else f"product {ln['product_id']}"
                    raise ValueError(
                        f"cannot receive {qty:g} × {pname}: order line is for "
                        f"{ordered:g} and {already:g} already received")
            session.add(GRNLine(grn_id=grn.id, product_id=ln["product_id"],
                                qty=qty, unit_cost=cost))
            session.add(StockMove(
                product_id=ln["product_id"], shop_id=shop_id, qty=qty,
                unit_cost=cost, reason="grn",
                ref_type="grn", ref_id=grn.id, ref_uuid=grn.uuid,
                moved_at=when or datetime.utcnow(),
            ))
            if p and p.track_serial:
                for _ in range(int(qty)):
                    session.add(Serial(
                        product_id=p.id, shop_id=shop_id, status="in_stock",
                        serial=ln.get("serial", "") or "",
                        grn_id=grn.id, cost=cost,
                    ))
            left = qty
            for_requests = 0.0
            for pl in po_lines:
                take = min(left, max(float(pl.qty or 0.0) - float(pl.received_qty or 0.0), 0.0))
                pl.received_qty = float(pl.received_qty or 0.0) + take
                left -= take
                if pl.request_line_id:
                    for_requests += take
            stock_part[ln["product_id"]] = stock_part.get(ln["product_id"], 0.0) + qty - for_requests
            goods_total += qty * cost
        grn.total = round(goods_total, 2)
        session.flush()  # pending moves must be queryable for costing below

        # moving average: fold the receipt into the product cost, then add
        # the per-unit landed-cost share pro-rata by value. Product cost is
        # shared by every shop, so it is weighted by stock in all of them.
        on_hand = stock_map(session)
        for ln in lines:
            p = session.get(Product, ln["product_id"])
            if not p:
                continue
            qty = float(ln["qty"])
            cost = float(ln.get("unit_cost", 0.0))
            if qty <= 0:
                continue
            cur_qty = on_hand.get(p.id, 0.0) - qty  # move already added
            old_value = max(cur_qty, 0.0) * (p.cost or 0.0)
            new_avg = (old_value + qty * cost) / (max(cur_qty, 0.0) + qty)
            p.cost = round(new_avg, 2)
        if landed_cost > 0 and goods_total > 0:
            for ln in lines:
                share = (ln["qty"] * ln.get("unit_cost", 0)) / goods_total
                extra = landed_cost * share
                qty = float(ln["qty"])
                add_cost = extra / qty if qty else 0.0
                p = session.get(Product, ln["product_id"])
                if p:
                    p.cost = round(p.cost + add_cost, 2)
                # burden the inbound ledger row too so COGS matches
                mv = session.execute(
                    select(StockMove).where(
                        StockMove.ref_type == "grn", StockMove.ref_id == grn.id,
                        StockMove.product_id == ln["product_id"],
                    ).limit(1)
                ).scalar_one_or_none()
                if mv:
                    mv.unit_cost = round((mv.unit_cost or 0.0) + add_cost, 4)

        if po_id:
            po = session.get(PurchaseOrder, po_id)
            if po:
                plines = session.execute(select(POLine).where(POLine.po_id == po_id)).scalars().all()
                if all(l.received_qty >= l.qty - 1e-9 for l in plines):
                    po.status = "received"
                else:
                    po.status = "partial"

        # AP + journal: Inventory dr, Input VAT dr, AP cr (+ landed cost)
        # Inventory is booked net of recoverable GST (GST18 rate on goods)
        payable_total = round(goods_total + landed_cost, 2)
        vat_rate = 0.0
        any_product = session.get(Product, lines[0]["product_id"]) if lines else None
        if any_product and any_product.tax_rate_id:
            tr = session.get(TaxRate, any_product.tax_rate_id)
            vat_rate = tr.rate if tr and not tr.inclusive else 0.0
        goods_net = round(goods_total / (1 + vat_rate), 2) if vat_rate else round(goods_total, 2)
        input_vat = round(payable_total - goods_net - landed_cost, 2) if vat_rate else 0.0
        grn.vat_amount = input_vat
        session.add(Payable(
            supplier_id=supplier_id, grn_id=grn.id, number=grn.number,
            amount=payable_total, status="open",
            due_date=when or datetime.utcnow(),
            created_at=when or datetime.utcnow(),
        ))
        je_lines = [("1300", round(goods_net + landed_cost, 2), 0)]
        if input_vat > 0:
            je_lines.append(("1450", input_vat, 0))
        je_lines.append(("2100", 0, payable_total))
        accounting.post(
            session, f"GRN {grn.number}",
            je_lines,
            source="grn", ref_type="grn", ref_id=grn.id, ref_uuid=grn.uuid,
            shop_id=shop_id, date=when,
        )
        # ---------------- purchase commission (phase 5)
        # % of landed purchase value to the buyer who sourced the deal;
        # accrued as kind="purchase" and paid out via Staff & Commissions.
        if purchaser_id:
            from ..models import Commission, Staff
            buyer = session.get(Staff, purchaser_id)
            if buyer and buyer.active and buyer.commission_rate > 0:
                base = round(goods_total + landed_cost, 2)
                session.add(Commission(
                    staff_id=buyer.id, payee_type="staff", kind="purchase",
                    sale_id=0, shop_id=shop_id,
                    amount=round(base * buyer.commission_rate, 2),
                    month=(when or datetime.utcnow()).strftime("%Y-%m"),
                    note=f"Purchase {grn.number} — {buyer.name}"))
        session.flush()
        # POS backorders for these products in this shop are now servable
        from . import backorders as bo_svc
        bo_svc.fulfil_from_grn(session, grn, when=when)
        capture(session, grn, "insert", t)
        from . import supply
        if supply.is_ho(session, shop_id):
            supply.on_receipt(session, grn, stock_part, t)
    return grn


# ------------------------------------------------------------------ purchase invoices

VARIANCE_EXPENSE = "5170"   # Inventory Shrinkage / stock variance
VARIANCE_INCOME = "5160"    # Purchase Returns & Allowances (contra)


def _pdate(value):
    """Accept 'YYYY-MM-DD' strings (HTML date inputs), date or datetime."""
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
            try:
                return datetime.strptime(value[:10], fmt)
            except ValueError:
                continue
        return None
    return value


def _match_status(session: Session, inv: PurchaseInvoice,
                  lines: list[PurchaseInvoiceLine]) -> str:
    """Three-way match PO ↔ GRN ↔ invoice (per product: qty and price)."""
    if not inv.grn_id and not inv.po_id:
        return "no_ref"
    status = "matched"
    for ln in lines:
        po_qty = grn_qty = po_cost = grn_cost = 0.0
        if inv.po_id:
            pl = session.execute(select(POLine).where(
                POLine.po_id == inv.po_id,
                POLine.product_id == ln.product_id)).scalars().first()
            if pl:
                po_qty, po_cost = pl.qty, pl.unit_cost
        if inv.grn_id:
            gl = session.execute(select(GRNLine).where(
                GRNLine.grn_id == inv.grn_id,
                GRNLine.product_id == ln.product_id)).scalars().first()
            if gl:
                grn_qty, grn_cost = gl.qty, gl.unit_cost
        if grn_qty and ln.qty > grn_qty + 1e-6:
            status = "qty_var"
        elif po_qty and ln.qty > po_qty + 1e-6:
            status = "qty_var"
        else:
            # GRN/PO costs carry VAT embedded (payable = entered cost); the
            # invoice line is net + tax%, so compare gross amounts.
            inv_gross = ln.unit_cost * (1 + ln.tax_rate / 100.0) * (1 - ln.discount / 100.0)
            ref_cost = grn_cost or po_cost
            if ref_cost and abs(inv_gross - ref_cost) > 0.01:
                status = "price_var"
        if status != "matched":
            break
    return status


def create_purchase_invoice(
    session: Session, *, shop_id: int, supplier_id: int, user_id: int | None,
    lines: list[dict], supplier_inv_no: str = "", supplier_inv_date=None,
    due_date=None, po_id: int | None = None, grn_id: int | None = None,
    discount: float = 0.0, charges: float = 0.0, note: str = "",
    purchase_mode: str = "credit", prefix=None,
    when: datetime | None = None,
) -> PurchaseInvoice:
    """Record the supplier's invoice. Duplicate (supplier, invoice-no) blocked.

    Stock/VAT were posted at GRN; here we book only the variance between the
    supplier bill and the GRN-borne payable, and keep the AP subledger equal
    to the supplier bill.
    """
    if not lines:
        raise ValueError("no lines")
    if po_id:
        po = session.get(PurchaseOrder, po_id)
        if po and po.status in ("draft", "cancelled"):
            raise ValueError(f"purchase order {po.number} is {po.status}: send it before billing it")
    if supplier_inv_no:
        dup = session.execute(
            select(PurchaseInvoice).where(
                PurchaseInvoice.supplier_id == supplier_id,
                PurchaseInvoice.supplier_inv_no == supplier_inv_no,
                PurchaseInvoice.status != "cancelled",
            ).limit(1)
        ).scalars().first()
        if dup:
            raise ValueError(
                f"Duplicate supplier invoice: {supplier_inv_no} already recorded as {dup.number}")
    when = when or datetime.utcnow()
    supplier_inv_date = _pdate(supplier_inv_date) or when
    due_date = _pdate(due_date)
    with txn() as t:
        # always keep the PO↔GRN↔invoice chain: derive po_id from the
        # GRN when the form could not supply it
        if grn_id and not po_id:
            g = session.get(GRN, grn_id)
            po_id = g.po_id if g else None
        inv = PurchaseInvoice(
            number=purchase_entry.number(session, PurchaseInvoice, prefix),
            supplier_id=supplier_id, shop_id=shop_id,
            po_id=po_id, grn_id=grn_id,
            purchase_mode=purchase_mode if purchase_mode in ("cash", "credit") else "credit",
            supplier_inv_no=supplier_inv_no,
            supplier_inv_date=supplier_inv_date or when,
            due_date=due_date, discount=round(discount, 2),
            charges=round(charges, 2), note=note,
            created_by=user_id, created_at=when,
        )
        goods_total = tax_total = 0.0
        look = tax_categories.Lookup(session)
        ilines: list[PurchaseInvoiceLine] = []
        for ln in lines:
            p = session.get(Product, ln["product_id"])
            qty = float(ln["qty"])
            cost = float(ln.get("unit_cost", 0.0))
            disc = float(ln.get("discount", 0.0))
            rate = float(ln.get("tax_rate", 0.0))
            if ln.get("cost_includes_tax") is True:
                # Keep full precision until line totals, including for bulk purchases.
                cost /= 1 + rate / 100
            hsn = ln.get("hsn_code", "") or look.hsn(p)
            gross = qty * cost
            net = gross * (1 - disc / 100.0)
            tax_amt = net * rate / 100.0
            line_total = round(net + tax_amt, 2)
            _f = lambda k: float(ln.get(k) or 0)  # noqa: E731
            def power(k):
                return None if ln.get(k) in (None, "") else float(ln[k])
            row = PurchaseInvoiceLine(
                invoice_id=0,
                product_id=ln["product_id"], qty=qty, unit_cost=cost,
                sales_rate=_f("sales_rate"),
                particulars=str(ln.get("particulars", "") or "")[:200],
                brand=str(ln.get("brand", "") or "")[:60],
                model=str(ln.get("model", "") or "")[:60],
                colour=str(ln.get("colour", "") or "")[:40],
                size=str(ln.get("size", "") or "")[:20],
                barcode=str(ln.get("barcode", "") or "")[:40],
                rx_eye=str(ln.get("rx_eye", "") or "")[:4],
                rx_sph=power("rx_sph"), rx_cyl=power("rx_cyl"),
                rx_axis=power("rx_axis"), rx_add=power("rx_add"),
                discount=disc, tax_rate=rate, hsn_code=hsn,
                line_total=line_total,
            )
            ilines.append(row)
            session.add(row)
            goods_total += net
            tax_total += tax_amt
        # header discount is an absolute amount (see form label), applied once
        total = round(goods_total - inv.discount + tax_total + charges, 2)
        inv.goods_total = round(goods_total, 2)
        inv.tax_amount = round(tax_total, 2)
        inv.total = total
        if grn_id:
            grn = session.get(GRN, grn_id)
            if grn:
                # payable born at GRN = grn.total + landed (VAT is embedded);
                # that is the baseline the supplier bill reconciles against.
                inv.grn_total = round(grn.total + grn.landed_cost, 2)
        elif po_id:
            po = session.get(PurchaseOrder, po_id)
            if po:
                inv.grn_total = round(po.total, 2)
        session.add(inv)
        session.flush()
        for row in ilines:
            row.invoice_id = inv.id
        inv.match_status = _match_status(session, inv, ilines)

        # AP treatment:
        #  - payable exists (born at GRN): book only the variance so the AP
        #    subledger ends at the supplier bill total.
        #  - no payable (invoice without receipt — pure expense buy): book the
        #    full bill as expense and create the payable.
        payable = None
        if grn_id:
            payable = session.execute(
                select(Payable).where(Payable.grn_id == grn_id).limit(1)
            ).scalars().first()
        ref = supplier_inv_no or inv.number
        if payable is None:
            accounting.post(
                session, f"PI {inv.number} ({ref})",
                [(VARIANCE_EXPENSE, total, 0), ("2100", 0, total)],
                source="purchase_invoice", ref_type="purchase_invoice",
                ref_id=inv.id, ref_uuid=inv.uuid, shop_id=shop_id, date=when,
            )
            payable = Payable(
                supplier_id=supplier_id, grn_id=None, invoice_id=inv.id,
                number=f"{inv.number} / {ref}" if supplier_inv_no else inv.number,
                amount=total, status="open", due_date=due_date or when,
                created_at=when,
            )
            session.add(payable)
        else:
            variance = round(total - inv.grn_total, 2)
            if abs(variance) > 0.01:
                if variance > 0:
                    accounting.post(
                        session, f"PI {inv.number} variance ({ref})",
                        [(VARIANCE_EXPENSE, variance, 0), ("2100", 0, variance)],
                        source="purchase_invoice", ref_type="purchase_invoice",
                        ref_id=inv.id, ref_uuid=inv.uuid, shop_id=shop_id, date=when,
                    )
                else:
                    accounting.post(
                        session, f"PI {inv.number} variance ({ref})",
                        [("2100", -variance, 0), (VARIANCE_INCOME, 0, -variance)],
                        source="purchase_invoice", ref_type="purchase_invoice",
                        ref_id=inv.id, ref_uuid=inv.uuid, shop_id=shop_id, date=when,
                    )
                payable.amount = round(payable.amount + variance, 2)
            payable.invoice_id = inv.id
            if due_date:
                payable.due_date = due_date
        if supplier_inv_no:
            payable.number = f"{inv.number} / {supplier_inv_no}"
        session.flush()
        capture(session, inv, "insert", t)
    return inv


def pay_purchase_invoice(session: Session, inv_id: int, amount: float,
                         method: str = "bank", user_id: int | None = None,
                         when: datetime | None = None) -> PurchaseInvoice:
    """Pay a supplier invoice: dr AP, cr cash/bank; keeps payable in step."""
    inv = session.get(PurchaseInvoice, inv_id)
    if not inv:
        raise ValueError("invoice not found")
    if inv.status == "cancelled":
        raise ValueError("invoice is cancelled")
    if inv.status == "paid":
        raise ValueError("invoice is already paid")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("payment must be positive")
    remaining = round(inv.total - inv.amount_paid, 2)
    if amount > remaining + 0.01:
        raise ValueError(f"payment exceeds remaining balance ({remaining:.2f})")
    when = when or datetime.utcnow()
    cash_code = "1100" if method == "cash" else "1120"
    with txn() as t:
        accounting.post(
            session, f"Supplier payment {inv.number}",
            [("2100", amount, 0), (cash_code, 0, amount)],
            source="payment", ref_type="purchase_invoice",
            ref_id=inv.id, ref_uuid=inv.uuid, shop_id=inv.shop_id,
            date=when, user_id=user_id or 0,
        )
        inv.amount_paid = round(inv.amount_paid + amount, 2)
        inv.status = "paid" if inv.amount_paid >= inv.total - 1e-6 else "part_paid"
        payable = session.execute(
            select(Payable).where(Payable.invoice_id == inv.id).limit(1)
        ).scalars().first()
        if payable:
            payable.paid = round(payable.paid + amount, 2)
            payable.status = "paid" if payable.paid >= payable.amount - 1e-6 else "partial"
        session.flush()
        capture(session, inv, "update", t)
    return inv


def cancel_purchase_invoice(session: Session, inv_id: int,
                            user_id: int | None = None) -> PurchaseInvoice:
    """Cancel an unpaid invoice; reverses any variance posting. Paid invoices
    cannot be cancelled — refund via a credit note instead."""
    inv = session.get(PurchaseInvoice, inv_id)
    if not inv:
        raise ValueError("invoice not found")
    if inv.status == "cancelled":
        return inv
    if inv.amount_paid > 0:
        raise ValueError("invoice has payments — refund via credit note instead")
    with txn() as t:
        payable = session.execute(
            select(Payable).where(Payable.invoice_id == inv.id).limit(1)
        ).scalars().first()
        if not inv.grn_id:
            if inv.total > 0.01:
                accounting.post(
                    session, f"PI {inv.number} cancellation",
                    [("2100", inv.total, 0), (VARIANCE_EXPENSE, 0, inv.total)],
                    source="purchase_invoice", ref_type="purchase_invoice",
                    ref_id=inv.id, ref_uuid=inv.uuid, shop_id=inv.shop_id,
                    user_id=user_id or 0,
                )
            if payable:
                session.delete(payable)
        else:
            variance = round(inv.total - inv.grn_total, 2)
            if abs(variance) > 0.01:
                if variance > 0:   # was: expense dr, AP cr → reverse
                    accounting.post(
                        session, f"PI {inv.number} cancellation",
                        [("2100", variance, 0), (VARIANCE_EXPENSE, 0, variance)],
                        source="purchase_invoice", ref_type="purchase_invoice",
                        ref_id=inv.id, ref_uuid=inv.uuid, shop_id=inv.shop_id,
                        user_id=user_id or 0,
                    )
                else:
                    accounting.post(
                        session, f"PI {inv.number} cancellation",
                        [(VARIANCE_INCOME, -variance, 0), ("2100", 0, -variance)],
                        source="purchase_invoice", ref_type="purchase_invoice",
                        ref_id=inv.id, ref_uuid=inv.uuid, shop_id=inv.shop_id,
                        user_id=user_id or 0,
                    )
                if payable:
                    payable.amount = round(payable.amount - variance, 2)
            if payable:
                payable.invoice_id = None
                payable.number = payable.number.split(" / ")[0]
        inv.status = "cancelled"
        session.flush()
        capture(session, inv, "update", t)
    return inv
