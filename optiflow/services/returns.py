"""Giving ordered goods back: a shop returns something head office sent or
bought for it, says why, and head office decides what happens to it.

The goods stay in the shop's stock until head office accepts. Then they go back
to the supplier (what is owed for them goes down), back to the shop that sent
them, or are written off. A replacement is asked for in the same step.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (GRN, GRNLine, MaterialReturn, Payable, POLine, Product, PurchaseOrder, SalesOrder,
                      SalesOrderLine,
                      Shop, StockMove, StockRequest, StockRequestLine, Supplier, TransferLine)
from . import accounting, notices, shop_supply
from .common import next_number, stock_on_hand
from .sync_capture import capture, txn

# why optical goods come back: (group, [(code, label)])
REASONS = [
    ("Damaged or faulty", [
        ("transit", "Arrived damaged or broken"),
        ("scratched", "Lens or frame is scratched"),
        ("part", "Broken or missing part (hinge, screw, nose pad, temple)"),
        ("defect", "Manufacturing defect"),
        ("coating", "Lens coating is peeling, bubbling or uneven"),
        ("broke_fitting", "Lens broke or chipped while fitting"),
    ]),
    ("Not what was ordered", [
        ("wrong_item", "Wrong product sent"),
        ("wrong_colour", "Wrong colour or size"),
        ("wrong_power", "Wrong lens power (SPH, CYL or add)"),
        ("wrong_axis", "Wrong axis, PD or fitting height"),
        ("wrong_type", "Wrong lens type, index, tint or coating"),
        ("pair", "Right and left lenses do not match"),
        ("no_fit", "Lens does not fit the frame"),
        ("extra", "More sent than ordered, or sent twice"),
    ]),
    ("Expiry and packing", [
        ("expired", "Expired or close to its expiry date"),
        ("seal", "Pack opened or seal broken"),
    ]),
    ("Customer", [
        ("cancelled", "Customer cancelled the order"),
        ("rx_changed", "Customer's power changed, or the lens is not comfortable"),
        ("late", "Arrived too late for the customer"),
    ]),
    ("Other", [
        ("recall", "Recalled by the maker or supplier"),
        ("fake", "Suspected not genuine"),
        ("unsold", "Not selling"),
        ("other", "Another reason (write it in the note)"),
    ]),
]
LABEL = {code: label for _, rows in REASONS for code, label in rows}
# goods in these cases cannot be sold by another shop
SPOILT = {"transit", "scratched", "part", "defect", "coating", "broke_fitting", "expired", "seal", "fake"}
STATUS_LABEL = {"pending": "Waiting for head office", "accepted": "Accepted", "rejected": "Not accepted",
                "cancelled": "Cancelled"}
OUTCOME_LABEL = {"supplier": "back to the supplier", "shop": "back to the shop that sent it",
                 "scrap": "written off"}


def given_back(session: Session, request_line_id: int) -> float:
    return float(session.execute(select(func.coalesce(func.sum(MaterialReturn.qty), 0.0)).where(
        MaterialReturn.request_line_id == request_line_id,
        MaterialReturn.status.in_(("pending", "accepted")))).scalar() or 0.0)


def waiting_qty(session: Session, shop_id: int, product_id: int, skip: int = 0) -> float:
    """Already set aside for other returns head office has not answered."""
    return float(session.execute(select(func.coalesce(func.sum(MaterialReturn.qty), 0.0)).where(
        MaterialReturn.shop_id == shop_id, MaterialReturn.product_id == product_id,
        MaterialReturn.status == "pending", MaterialReturn.id != skip)).scalar() or 0.0)


def returnable(session: Session, req: StockRequest) -> list[dict]:
    """What of a received request can still be given back."""
    if req.status != "received":
        return []
    out = []
    for ln in session.execute(select(StockRequestLine).where(
            StockRequestLine.request_id == req.id).order_by(StockRequestLine.id)).scalars():
        left = round(ln.qty - given_back(session, ln.id), 3)
        if left > 1e-6:
            so = session.get(SalesOrderLine, ln.so_line_id) if ln.so_line_id else None
            out.append({"line": ln, "side": {"od": "right eye", "os": "left eye"}.get(so.rx_eye if so else "", ""), "product": session.get(Product, ln.product_id), "left": left,
                        "stock": stock_on_hand(session, ln.product_id, req.shop_id)})
    return out


def _source_grn(session: Session, ret: MaterialReturn) -> tuple[GRN, GRNLine] | None:
    """The goods receipt the item came in on."""
    stmt = (select(GRN, GRNLine).join(GRNLine, GRNLine.grn_id == GRN.id)
            .where(GRNLine.product_id == ret.product_id))
    # bought for the shop through head office: received at head office on that PO
    stmt = stmt.where(GRN.po_id == ret.po_id) if ret.po_id else stmt.where(GRN.shop_id == ret.shop_id)
    return session.execute(stmt.order_by(GRN.id.desc()).limit(1)).first()


def supplier_of(session: Session, ret: MaterialReturn) -> Supplier | None:
    src = _source_grn(session, ret)
    return session.get(Supplier, src[0].supplier_id) if src else None


def create(session: Session, *, shop_id: int, product_id: int, qty: float, reason: str, wants: str,
           note: str, user_id: int | None, request_line_id: int | None = None) -> MaterialReturn:
    note = " ".join(str(note or "").split())[:300]
    if reason not in LABEL:
        raise ValueError("pick why it is given back")
    if reason == "other" and not note:
        raise ValueError("write the reason in the note")
    if qty <= 0:
        raise ValueError("enter how many are given back")
    req = line = None
    if request_line_id:
        line = session.get(StockRequestLine, request_line_id)
        req = session.get(StockRequest, line.request_id) if line else None
        from .stock_requests import is_ho_shop
        at_ho = req is not None and req.status == "at_ho" and is_ho_shop(session, shop_id)
        if not req or not (at_ho or (req.shop_id == shop_id and req.status == "received")):
            raise ValueError("only goods that arrived at this shop can be given back")
        product_id = line.product_id
        left = round(line.qty - given_back(session, line.id), 3)
        if qty > left + 1e-6:
            raise ValueError(f"only {max(left, 0):g} of this can still be given back")
    p = session.get(Product, product_id) if product_id else None
    if not p or p.kind == "service":
        raise ValueError("pick the product to give back")
    free = stock_on_hand(session, p.id, shop_id) - waiting_qty(session, shop_id, p.id)
    if qty > free + 1e-6:
        raise ValueError(f"this shop holds only {max(free, 0):g} of {p.name}. If the customer has it, "
                         "refund the sale first so it is back in stock")
    cost = float(p.cost or 0.0)
    if req and req.po_id and session.get(PurchaseOrder, req.po_id) is not None:
        row = session.execute(select(POLine.unit_cost).where(
            POLine.po_id == req.po_id, POLine.product_id == p.id).limit(1)).scalar()
        cost = float(row if row is not None else cost)
    elif req and req.transfer_id:
        row = session.execute(select(TransferLine.unit_cost).where(
            TransferLine.transfer_id == req.transfer_id, TransferLine.product_id == p.id).limit(1)).scalar()
        cost = float(row if row is not None else cost)
    ret = MaterialReturn(
        number=next_number(session, MaterialReturn, "RET"), shop_id=shop_id, product_id=p.id, qty=qty,
        unit_cost=cost, reason=reason, wants="credit" if wants == "credit" else "replace", note=note,
        request_id=req.id if req else None, request_line_id=line.id if line else None,
        order_id=req.order_id if req else None, po_id=req.po_id if req else None,
        transfer_id=req.transfer_id if req else None, created_by=user_id)
    with txn() as t:
        session.add(ret)
        session.flush()
        capture(session, ret, "insert", t)
    return ret


def outcomes(session: Session, ret: MaterialReturn) -> list[str]:
    """What head office can do with it, the likeliest first."""
    spoilt, can = ret.reason in SPOILT, []
    if supplier_of(session, ret):
        can.append("supplier")
    if ret.transfer_id:
        can.append("shop")
    can.append("scrap")
    # spoilt goods do not go back on another shop's shelf unless head office says so
    if ret.transfer_id:
        can.sort(key=lambda o: {"scrap": 0, "supplier": 1, "shop": 2}[o] if spoilt
                 else {"shop": 0, "supplier": 1, "scrap": 2}[o])
    return can


def _answer(session: Session, ret: MaterialReturn, status: str, reply: str, user_id: int | None) -> None:
    ret.status, ret.reply = status, str(reply or "").strip()[:300]
    ret.handled_by, ret.handled_at = user_id, datetime.utcnow()


def _to_supplier(session: Session, ret: MaterialReturn, product: Product, user_id: int | None, t,
                 books_of: int) -> None:
    """Goods go back to the supplier: stock and what is owed for them go down,
    with the GST that was claimed on them. books_of: whose stock it was, head
    office's once it has credited the shop."""
    src = _source_grn(session, ret)
    if not src:
        raise ValueError("no supplier delivery is on record for this item — choose another way")
    grn, line = src
    value = round(ret.qty * line.unit_cost, 2)
    ret.unit_cost, ret.po_id = line.unit_cost, ret.po_id or grn.po_id
    move = StockMove(product_id=product.id, shop_id=ret.shop_id, qty=-ret.qty, unit_cost=line.unit_cost,
                     reason="supplier_return", ref_type="material_return", ref_id=ret.id, ref_uuid=ret.uuid,
                     note=f"{ret.number} · {LABEL[ret.reason]}"[:200])
    session.add(move)
    session.flush()
    capture(session, move, "insert", t)
    if value <= 0:
        return
    vat = round(value * (grn.vat_amount or 0.0) / grn.total, 2) if grn.total else 0.0
    # an invoice still open is simply smaller; one already paid leaves money with the supplier
    owed = 0.0
    pay = session.execute(select(Payable).where(Payable.grn_id == grn.id).order_by(Payable.id.desc())).scalars().first()
    if pay:
        owed = round(min(max(pay.amount - pay.paid, 0.0), value), 2)
        if owed > 0:
            pay.amount = round(pay.amount - owed, 2)
            if pay.amount - pay.paid <= 0.009:
                pay.status = "paid"
            capture(session, pay, "update", t)
    lines = [("2100", owed, 0)] if owed > 0 else []
    if value - owed > 0.009:
        lines.append(("1255", round(value - owed, 2), 0))
    lines.append(("1300", 0, round(value - vat, 2)))
    if vat > 0:
        lines.append(("1450", 0, vat))
    accounting.post(session, f"Return {ret.number} to supplier", lines, source="material_return",
                    ref_type="material_return", ref_id=ret.id, ref_uuid=ret.uuid, shop_id=books_of,
                    user_id=user_id or 0)


def accept(session: Session, ret: MaterialReturn, *, outcome: str, replace: bool, reply: str,
           user_id: int | None) -> StockRequest | None:
    """Head office takes it back; returns the replacement request, if any."""
    if ret.status != "pending":
        raise ValueError("this return has already been answered")
    if outcome not in outcomes(session, ret):
        raise ValueError("pick what happens to the goods")
    product = session.get(Product, ret.product_id)
    if ret.qty > stock_on_hand(session, product.id, ret.shop_id) + 1e-6:
        raise ValueError(f"the shop no longer has {ret.qty:g} of {product.name}")
    with txn() as t:
        # sold to the shop by head office: the shop gets its money back
        seller = shop_supply.credit_return(session, ret, gone=outcome == "scrap", user_id=user_id)
        if outcome == "supplier":
            _to_supplier(session, ret, product, user_id, t, seller or ret.shop_id)
        elif outcome == "shop":
            from ..models import Transfer
            tr = session.get(Transfer, ret.transfer_id)
            for shop_id, qty, why in ((ret.shop_id, -ret.qty, "transfer_out"), (tr.from_shop, ret.qty, "transfer_in")):
                move = StockMove(product_id=product.id, shop_id=shop_id, qty=qty, unit_cost=ret.unit_cost,
                                 reason=why, ref_type="material_return", ref_id=ret.id, ref_uuid=ret.uuid,
                                 note=ret.number)
                session.add(move)
                session.flush()
                capture(session, move, "insert", t)
        else:
            from . import damages
            damages.record(session, product_id=product.id, qty=ret.qty, shop_id=ret.shop_id, user_id=user_id,
                           reason={"expired": "expired", "scratched": "scratched"}.get(
                               ret.reason, "damaged" if ret.reason in SPOILT else "other"),
                           note=f"{ret.number}: {LABEL[ret.reason]}")
        ret.outcome = outcome
        _answer(session, ret, "accepted", reply, user_id)
        session.flush()
        new = _replacement(session, ret, user_id) if replace else None
        if new:
            ret.replacement_id = new.id
        capture(session, ret, "update", t)
        notices.post(session, shop_id=ret.shop_id, kind="return", user_id=user_id,
                     title=f"Return accepted: {ret.number}",
                     body=f"{ret.qty:g} × {product.name}: {OUTCOME_LABEL[outcome]}."
                     + (f" A replacement is on its way through head office as {new.number}." if new else "")
                     + (f" {ret.reply}" if ret.reply else ""),
                     link="/returns")
    return new


def _replacement(session: Session, ret: MaterialReturn, user_id: int | None) -> StockRequest:
    """A fresh request for the same item, for the same order when it is still open."""
    from .stock_requests import create_request, draft_po
    order = session.get(SalesOrder, ret.order_id) if ret.order_id else None
    line = session.get(StockRequestLine, ret.request_line_id) if ret.request_line_id else None
    open_order = order if order and order.status in ("open", "partial") else None
    asked = session.get(StockRequest, ret.request_id) if ret.request_id else None
    req = create_request(session, shop_id=asked.shop_id if asked else ret.shop_id, user_id=ret.created_by or user_id,
                         order_id=open_order.id if open_order else None, note=f"Replacement for {ret.number}",
                         lines=[{"product_id": ret.product_id, "qty": ret.qty,
                                 "so_line_id": line.so_line_id if line and open_order else None}])
    if open_order:
        draft_po(session, req, user_id)
    return req


def reject(session: Session, ret: MaterialReturn, *, reply: str, user_id: int | None) -> None:
    if ret.status != "pending":
        raise ValueError("this return has already been answered")
    if not str(reply or "").strip():
        raise ValueError("say why it is not accepted, so the shop knows")
    with txn() as t:
        _answer(session, ret, "rejected", reply, user_id)
        capture(session, ret, "update", t)
    notices.post(session, shop_id=ret.shop_id, kind="return", title=f"Return not accepted: {ret.number}",
                 body=ret.reply, link="/returns", user_id=user_id)


def cancel(session: Session, ret: MaterialReturn, user_id: int | None) -> None:
    if ret.status != "pending":
        raise ValueError("head office has already answered this return")
    with txn() as t:
        _answer(session, ret, "cancelled", "", user_id)
        capture(session, ret, "update", t)


def rows(session: Session, rets: list[MaterialReturn], deciding: bool = False) -> list[dict]:
    out = []
    for r in rets:
        req = session.get(StockRequest, r.request_id) if r.request_id else None
        sup = supplier_of(session, r) if deciding or r.outcome == "supplier" else None
        new = session.get(StockRequest, r.replacement_id) if r.replacement_id else None
        out.append({"ret": r, "product": session.get(Product, r.product_id), "shop": session.get(Shop, r.shop_id),
                    "req": req, "order": session.get(SalesOrder, r.order_id) if r.order_id else None,
                    "supplier": sup.name if sup else "", "replacement": new,
                    "po": session.get(PurchaseOrder, r.po_id) if r.po_id else None,
                    "outcomes": outcomes(session, r) if deciding and r.status == "pending" else []})
    return out
