"""Head office supply: parcels with tracking codes, the check of goods that
reach head office, and franchises.

- Every parcel that leaves a shop or head office is a Shipment with a code
  (TRK-7KQ3M9XP). The shop or franchise it goes to follows it by that code:
  packed, handed to the courier (with the courier's own number), received.
- Goods bought for head office's own stock wait for their check (StockCheck)
  and cannot be given out until they pass. What fails goes back to the
  supplier, and a replacement can be ordered in the same step.
- A franchise is a separate business. Stock sent to it is sold to it: a bill
  at the price head office sets (cost price plus the franchise's markup,
  filled in), with GST. Head office records its payments; the balance is
  what the franchise owes. Franchises do not sign in: they follow their
  parcels from a tracking link and confirm them there.
"""
from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (GRN, Account, Franchise, FranchisePayment, FranchiseSupply, FranchiseSupplyLine, ParcelProblem,
                      Product, PurchaseOrder, SalesOrder, SalesOrderLine, Shipment, ShipmentEvent, Shop, StockCheck,
                      StockMove, StockRequest, Transfer, TransferLine)
from . import accounting, shop_supply
from .common import next_number
from .sync_capture import capture, txn

RECEIVABLE = "1230"          # Receivable — Franchises
STATUS_LABEL = {"packed": "Packed, waiting for the courier", "in_transit": "On the way",
                "received": "Received", "cancelled": "Cancelled"}
PAY_METHODS = {"bank": "Bank transfer", "upi": "UPI", "cash": "Cash", "cheque": "Cheque"}
_PAY_ACCOUNT = {"cash": "1100", "bank": "1120", "upi": "1120", "cheque": "1120"}
_CODE_CHARS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"     # no 0/O, 1/I/L: read out on the phone


def ensure_accounts(session: Session) -> bool:
    """Ledger accounts added after a database was made (the franchise receivable)."""
    from ..seed import COA
    have = set(session.execute(select(Account.code)).scalars())
    added = False
    for code, name, kind in COA:
        if code not in have:
            with txn() as t:
                acc = Account(code=code, name=name, type=kind)
                session.add(acc)
                session.flush()
                capture(session, acc, "insert", t)
            added = True
    return added


def _clean(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


# ------------------------------------------------------------------ parcels
def _code(session: Session) -> str:
    while True:
        code = "TRK-" + "".join(secrets.choice(_CODE_CHARS) for _ in range(8))
        if not session.execute(select(Shipment.id).where(Shipment.code == code)).first():
            return code


def _event(session: Session, sh: Shipment, status: str, note: str, t) -> None:
    ev = ShipmentEvent(shipment_id=sh.id, status=status, note=_clean(note, 300))
    session.add(ev)
    session.flush()
    capture(session, ev, "insert", t)


def ship(session: Session, *, kind: str, ref_id: int, from_name: str, to_name: str,
         courier: str = "", courier_ref: str = "") -> Shipment:
    """A parcel with its tracking code. Packed, or on the way at once when the
    courier is known."""
    courier, courier_ref = _clean(courier, 60), _clean(courier_ref, 80)
    sh = Shipment(code=_code(session), kind=kind, ref_id=ref_id, from_name=from_name[:120], to_name=to_name[:120])
    with txn() as t:
        session.add(sh)
        session.flush()
        _event(session, sh, "packed", f"Packed at {from_name}", t)
        if courier or courier_ref:
            _send(session, sh, courier, courier_ref, t)
        capture(session, sh, "insert", t)
    return sh


def _send(session: Session, sh: Shipment, courier: str, courier_ref: str, t) -> None:
    sh.courier, sh.courier_ref = courier, courier_ref
    sh.status, sh.sent_at = "in_transit", datetime.utcnow()
    _event(session, sh, "in_transit", "Handed to " + (courier or "the courier")
           + (f", their number {courier_ref}" if courier_ref else ""), t)


def ship_transfer(session: Session, tr: Transfer, courier: str = "", courier_ref: str = "") -> Shipment:
    shops = {s.id: s for s in session.execute(select(Shop).where(Shop.id.in_((tr.from_shop, tr.to_shop)))).scalars()}
    name = lambda sid: shops[sid].name if sid in shops else str(sid)  # noqa: E731
    return ship(session, kind="transfer", ref_id=tr.id, from_name=name(tr.from_shop), to_name=name(tr.to_shop),
                courier=courier, courier_ref=courier_ref)


def shipment_of(session: Session, kind: str, ref_id: int | None) -> Shipment | None:
    if not ref_id:
        return None
    return session.execute(select(Shipment).where(Shipment.kind == kind, Shipment.ref_id == ref_id)
                           .order_by(Shipment.id.desc())).scalars().first()


def by_code(session: Session, code: str) -> Shipment | None:
    code = "".join(str(code or "").split()).upper()
    if not code:
        return None
    if not code.startswith("TRK-") and len(code) == 8:
        code = "TRK-" + code
    return session.execute(select(Shipment).where(Shipment.code == code)).scalars().first()


def hand_to_courier(session: Session, sh: Shipment, courier: str, courier_ref: str) -> None:
    """Head office hands the parcel over, or corrects the courier's number."""
    courier, courier_ref = _clean(courier, 60), _clean(courier_ref, 80)
    if sh.status not in ("packed", "in_transit"):
        raise ValueError("this parcel has already arrived")
    if not courier and not courier_ref:
        raise ValueError("enter the courier, or their tracking number")
    with txn() as t:
        if sh.status == "packed":
            _send(session, sh, courier, courier_ref, t)
        else:
            sh.courier, sh.courier_ref = courier, courier_ref
            _event(session, sh, "in_transit", f"Courier details changed: {courier} {courier_ref}".strip(), t)
        capture(session, sh, "update", t)


def received(session: Session, sh: Shipment | None, *, by: str, problem: str = "", t=None) -> None:
    if sh is None or sh.status in ("received", "cancelled"):
        return

    def go(t):
        sh.status, sh.received_at, sh.received_by = "received", datetime.utcnow(), _clean(by, 120)
        if _clean(problem, 300):
            sh.problem = _clean(problem, 300)
        note = f"Received by {sh.received_by}" if sh.received_by else "Received"
        _event(session, sh, "received", note + (". Problem: " + sh.problem if sh.problem else ""), t)
        capture(session, sh, "update", t)
    if t is not None:
        go(t)
    else:
        with txn() as t2:
            go(t2)


def cancelled(session: Session, sh: Shipment | None, why: str, t) -> None:
    if sh is None or sh.status in ("received", "cancelled"):
        return
    sh.status = "cancelled"
    _event(session, sh, "cancelled", why, t)
    capture(session, sh, "update", t)


def lines_of(session: Session, sh: Shipment) -> list[tuple[Product | None, float]]:
    if sh.kind == "franchise":
        rows = session.execute(select(FranchiseSupplyLine.product_id, FranchiseSupplyLine.qty)
                               .where(FranchiseSupplyLine.supply_id == sh.ref_id)).all()
    elif sh.kind == "return":   # an order's glasses going back to head office
        rows = session.execute(select(SalesOrderLine.product_id, SalesOrderLine.qty)
                               .where(SalesOrderLine.order_id == sh.ref_id, SalesOrderLine.product_id.is_not(None))).all()
    else:
        rows = session.execute(select(TransferLine.product_id, TransferLine.qty)
                               .where(TransferLine.transfer_id == sh.ref_id)).all()
    return [(session.get(Product, pid), float(q)) for pid, q in rows]


def timeline(session: Session, sh: Shipment) -> list[dict]:
    """Every step the goods went through, oldest first: for goods a shop asked
    for, from the request to the parcel's arrival."""
    steps: list[dict] = []
    if sh.kind == "transfer":
        req = session.execute(select(StockRequest).where(StockRequest.transfer_id == sh.ref_id)).scalars().first()
        if req is not None:
            steps.append({"at": req.created_at, "label": f"Asked for ({req.number})", "note": ""})
            po = session.get(PurchaseOrder, req.po_id) if req.po_id else None
            if po is not None and po.status != "draft" and po.sent_at:
                steps.append({"at": po.sent_at, "label": "Ordered from the supplier",
                              "note": ("expected " + po.expected_date.strftime("%d/%m/%Y")) if po.expected_date else ""})
                grn = session.execute(select(GRN).where(GRN.po_id == po.id).order_by(GRN.id)).scalars().first()
                if grn is not None:
                    steps.append({"at": grn.received_date, "label": "Arrived at head office", "note": ""})
            from ..models import QualityCheck
            qc = session.execute(select(QualityCheck).where(
                QualityCheck.stage == "inward", QualityCheck.stock_request_id == req.id, QualityCheck.passed == True)  # noqa: E712
                .order_by(QualityCheck.id.desc())).scalars().first()
            if qc is not None:
                steps.append({"at": qc.checked_at, "label": "Checked and passed", "note": ""})
    labels = {"packed": "Packed", "in_transit": "Handed to the courier", "received": "Received",
              "cancelled": "Cancelled"}
    for ev in session.execute(select(ShipmentEvent).where(ShipmentEvent.shipment_id == sh.id)
                              .order_by(ShipmentEvent.id)).scalars():
        steps.append({"at": ev.at, "label": labels.get(ev.status, ev.status), "note": ev.note})
    return steps


def share_text(sh: Shipment, link: str) -> str:
    parts = [f"Your parcel from {sh.from_name}: {STATUS_LABEL.get(sh.status, sh.status).lower()}.",
             f"Tracking code {sh.code}."]
    if sh.courier or sh.courier_ref:
        parts.append(f"Courier: {sh.courier} {sh.courier_ref}".strip() + ".")
    if link:
        parts.append(f"Follow it here: {link}")
    return " ".join(parts)


def whatsapp(phone: str, text: str) -> str:
    from urllib.parse import quote
    from .customers import digits_of
    d = digits_of(phone)
    if len(d) == 10:
        d = "91" + d
    return f"https://wa.me/{d}?text={quote(text)}" if len(d) >= 11 else ""


# ------------------------------------------------- head office goods check
def is_ho(session: Session, shop_id: int | None) -> bool:
    shop = session.get(Shop, shop_id) if shop_id else None
    return bool(shop and shop.is_head_office)


def on_receipt(session: Session, grn: GRN, stock_part: dict[int, float], t) -> None:
    """Goods for head office's own stock reached it: they wait for their check."""
    for pid, q in stock_part.items():
        p = session.get(Product, pid)
        if q > 1e-9 and p is not None and p.kind != "service":
            sc = StockCheck(grn_id=grn.id, shop_id=grn.shop_id, product_id=pid, qty=q)
            session.add(sc)
            session.flush()
            capture(session, sc, "insert", t)


def waiting(session: Session, shop_id: int) -> dict[int, float]:
    """Qty per product still waiting for its check: not to be given out."""
    rows = session.execute(select(StockCheck.product_id, func.sum(StockCheck.qty))
                           .where(StockCheck.shop_id == shop_id, StockCheck.status == "waiting")
                           .group_by(StockCheck.product_id)).all()
    return {pid: float(q or 0.0) for pid, q in rows}


def check(session: Session, sc: StockCheck, *, ok_qty, reason: str = "", return_reason: str = "defect",
          replace: bool = True, user_id: int | None = None) -> PurchaseOrder | None:
    """Pass what is fine; what is not goes back to the supplier. Returns the
    replacement order, if one was made."""
    from . import returns
    if sc.status != "waiting":
        raise ValueError("these goods have already been checked")
    try:
        ok = float(ok_qty)
    except (TypeError, ValueError):
        raise ValueError("enter how many are fine")
    if ok < 0 or ok > sc.qty + 1e-9:
        raise ValueError(f"between 0 and {sc.qty:g} can be fine")
    failed = round(sc.qty - ok, 3)
    reason = _clean(reason, 300)
    if failed > 1e-9 and not reason:
        raise ValueError("say what is wrong with the ones that are not fine")
    grn = session.get(GRN, sc.grn_id)
    new_po = None
    with txn() as t:
        sc.ok_qty, sc.failed_qty, sc.reason = ok, failed, reason
        sc.status, sc.checked_by, sc.checked_at = "done", user_id, datetime.utcnow()
        capture(session, sc, "update", t)
    if failed > 1e-9:
        ret = returns.create(session, shop_id=sc.shop_id, product_id=sc.product_id, qty=failed,
                             reason=return_reason if return_reason in returns.LABEL else "defect",
                             wants="replace" if replace else "credit", note=f"Failed the goods check: {reason}",
                             user_id=user_id)
        with txn() as t:
            ret.po_id = grn.po_id if grn else None
            capture(session, ret, "update", t)
        session.flush()
        outcome = "supplier" if "supplier" in returns.outcomes(session, ret) else "scrap"
        returns.accept(session, ret, outcome=outcome, replace=False,
                       reply=f"Failed the goods check at head office: {reason}", user_id=user_id)
        with txn() as t:
            sc.return_id = ret.id
            capture(session, sc, "update", t)
        if replace and grn is not None and grn.supplier_id:
            from ..models import GRNLine
            from .purchasing import create_po
            cost = session.execute(select(GRNLine.unit_cost).where(
                GRNLine.grn_id == grn.id, GRNLine.product_id == sc.product_id).limit(1)).scalar() or 0.0
            new_po = create_po(session, shop_id=sc.shop_id, supplier_id=grn.supplier_id, user_id=user_id or 0,
                               lines=[{"product_id": sc.product_id, "qty": failed, "unit_cost": float(cost)}],
                               note=f"Replacement for {ret.number}: {reason}"[:200])
            with txn() as t:
                new_po.sent_at = datetime.utcnow()
                capture(session, new_po, "update", t)
    return new_po


# ----------------------------------------------------------------- transfers
def make_transfer(session: Session, *, from_shop: int, to_shop: int, lines: list[dict], user_id: int | None,
                  note: str = "", courier: str = "", courier_ref: str = "") -> Transfer:
    """Stock from one shop (or head office) to another: it leaves the sender
    when the receiver takes it in; until then it cannot be given twice."""
    from .stock_requests import available_map
    src, dst = session.get(Shop, from_shop), session.get(Shop, to_shop)
    if not src or not src.active:
        raise ValueError("pick the shop the goods leave from")
    if not dst or not dst.active or dst.id == src.id:
        raise ValueError("pick a different shop to send the goods to")
    have = available_map(session, src.id)
    clean: dict[int, float] = {}
    for ln in lines:
        try:
            pid, q = int(ln.get("product_id") or 0), float(ln.get("qty") or 0)
        except (TypeError, ValueError):
            raise ValueError("every line needs a product and a quantity")
        p = session.get(Product, pid) if pid else None
        if not p or q <= 0:
            raise ValueError("every line needs a product and a quantity above 0")
        if p.kind == "service":
            raise ValueError(f"{p.name} is a service: there is nothing to send")
        clean[pid] = clean.get(pid, 0.0) + q
    if not clean:
        raise ValueError("add at least one product")
    for pid, q in clean.items():
        if q > have.get(pid, 0.0) + 1e-6:
            p = session.get(Product, pid)
            raise ValueError(f"{src.name} has only {max(have.get(pid, 0.0), 0):g} of {p.name} free to send "
                             "(stock on its way out, held for orders or not yet checked is not counted)")
    tr = Transfer(number=next_number(session, Transfer, "TRF"), from_shop=src.id, to_shop=dst.id,
                  created_by=user_id or 0, note=_clean(note, 200))
    with txn() as t:
        session.add(tr)
        session.flush()
        shop_supply.add_lines(session, tr, list(clean.items()))
        session.flush()
        capture(session, tr, "insert", t)
    ship_transfer(session, tr, courier, courier_ref)
    return tr


def receive_checked(session: Session, tr: Transfer, ok: dict[int, float], *, note: str = "",
                    user_id: int | None = None, by: str = "", what: str = "damaged",
                    replace: bool = False) -> list[str]:
    """The receiving shop counts and looks over the parcel. Everything comes
    into its stock; what arrived damaged or short is written off there and the
    sender is told. Returns the problems found."""
    from . import damages, notices
    from .stock_requests import receive_transfer
    sent = {}
    for tl in session.execute(select(TransferLine).where(TransferLine.transfer_id == tr.id)).scalars():
        sent[tl.product_id] = sent.get(tl.product_id, 0.0) + float(tl.qty)
    bad = {}
    for pid, q in sent.items():
        got = ok.get(pid, q)
        try:
            got = float(got)
        except (TypeError, ValueError):
            raise ValueError("enter how many arrived in good condition")
        if got < 0 or got > q + 1e-9:
            raise ValueError(f"between 0 and {q:g} can have arrived in good condition")
        if q - got > 1e-9:
            bad[pid] = round(q - got, 3)
    note = _clean(note, 300)
    if bad and not note:
        raise ValueError("say what was wrong: damaged, missing or something else")
    problems = []
    for pid, q in bad.items():
        p = session.get(Product, pid)
        problems.append(f"{q:g} × {p.name if p else pid}")
    problem_text = (", ".join(problems) + f" not in good condition: {note}") if problems else ""
    # the problem is on the parcel before the stock arrives, so the receipt records it
    sh = shipment_of(session, "transfer", tr.id)
    if sh is not None and problem_text:
        with txn() as t:
            sh.problem = problem_text[:300]
            capture(session, sh, "update", t)
    receive_transfer(session, tr, by=by, user_id=user_id)
    missing = what == "missing"
    for pid, q in bad.items():
        # missing: lost on the way (the sender should look for it); damaged: written off here
        dmg = damages.record(session, product_id=pid, qty=q, reason="lost" if missing else "damaged",
                             shop_id=tr.to_shop, user_id=user_id,
                             note=f"{'Missing from' if missing else 'Arrived damaged on'} {tr.number}: {note}"[:200])
        # the shop pays only for what arrived in good condition
        shop_supply.credit(session, tr.id, pid, q, gone=True, user_id=user_id,
                           why="missing on arrival" if missing else "arrived damaged")
        # head office chases it: found, claimed from the courier, or written off
        add_problem(session, kind="missing" if missing else "damaged", shop_id=tr.to_shop, from_shop=tr.from_shop,
                    shipment=sh, transfer_id=tr.id, product_id=pid, qty=q,
                    value=round(q * float(dmg.unit_cost or 0), 2), damage_id=dmg.id, note=note, user_id=user_id)
    again = None
    if bad and replace:
        from .stock_requests import create_request
        again = create_request(session, shop_id=tr.to_shop, lines=[{"product_id": p, "qty": q} for p, q in bad.items()],
                               user_id=user_id, note=f"Replacement for what was {'missing from' if missing else 'damaged in'} "
                                                     f"{tr.number}: {note}"[:300])
    if problems:
        dst = session.get(Shop, tr.to_shop)
        notices.post(session, shop_id=tr.from_shop, kind="warn", user_id=user_id,
                     title=f"{'Missing from' if missing else 'Damaged in'} parcel {tr.number}",
                     body=f"{dst.name if dst else 'The shop'} received it with " + problem_text
                          + (" Please check whether it was left behind or lost by the courier." if missing else "")
                          + (f" They asked for a replacement: {again.number}." if again else ""),
                     link="/head-office#outgoing")
    return problems


# ---------------------------------------------------------------- franchises
def save_franchise(session: Session, f: Franchise | None, form) -> Franchise:
    from .customers import digits_of
    name = _clean(form.get("name"), 120)
    phone = _clean(form.get("phone"), 40)
    if not name:
        raise ValueError("enter the franchise's name")
    if len(digits_of(phone)) < 10:
        raise ValueError("enter the franchise's phone number: parcels and bills are shared on it")
    try:
        markup = float(form.get("markup_pct") or 0)
    except (TypeError, ValueError):
        raise ValueError("enter the markup as a number")
    if markup < 0 or markup > 500:
        raise ValueError("the markup is between 0 and 500 %")
    gstin = _clean(form.get("gstin"), 20).upper().replace(" ", "")
    if gstin and len(gstin) != 15:
        raise ValueError("a GSTIN has 15 characters")
    new = f is None
    if new:
        taken = set(session.execute(select(Franchise.code)).scalars())
        n = len(taken) + 1
        while f"FR{n:02d}" in taken:
            n += 1
        f = Franchise(code=f"FR{n:02d}")
    f.name, f.phone, f.markup_pct, f.gstin = name, phone, markup, gstin
    f.owner = _clean(form.get("owner"), 120)
    f.place = _clean(form.get("place"), 80)
    f.address = _clean(form.get("address"), 300)
    f.state = _clean(form.get("state"), 40) or "Kerala"
    f.note = _clean(form.get("note"), 300)
    if "active" in form or not new:
        f.active = bool(form.get("active", "1" if new else ""))
    with txn() as t:
        if new:
            session.add(f)
        session.flush()
        capture(session, f, "insert" if new else "update", t)
    return f


def price_for(product: Product, franchise: Franchise) -> float:
    return round(float(product.cost or 0.0) * (1 + float(franchise.markup_pct or 0.0) / 100), 2)


def supply(session: Session, franchise: Franchise, lines: list[dict], *, user_id: int | None, note: str = "",
           courier: str = "", courier_ref: str = "") -> FranchiseSupply:
    """Sell and send checked head office stock to a franchise: the bill, the
    stock leaving head office, the ledger and the parcel."""
    from .stock_requests import available_map, head_office_shop
    if not franchise or not franchise.active:
        raise ValueError("pick the franchise to send to")
    ho = head_office_shop(session)
    have = available_map(session, ho.id)
    rows = []
    for ln in lines:
        try:
            pid, q = int(ln.get("product_id") or 0), float(ln.get("qty") or 0)
            price = float(ln.get("unit_price"))
        except (TypeError, ValueError):
            raise ValueError("every line needs a product, a quantity and a price")
        p = session.get(Product, pid) if pid else None
        if not p or q <= 0:
            raise ValueError("every line needs a product and a quantity above 0")
        if p.kind == "service":
            raise ValueError(f"{p.name} is a service: there is nothing to send")
        if price < 0:
            raise ValueError("a price cannot be below 0")
        if q > have.get(pid, 0.0) + 1e-6:
            raise ValueError(f"head office has only {max(have.get(pid, 0.0), 0):g} of {p.name} checked and "
                             "free to send")
        have[pid] = have.get(pid, 0.0) - q
        rate = float(p.tax_rate or 0.0)
        rows.append((p, q, round(price, 2), rate, round(q * price * rate, 2)))
    if not rows:
        raise ValueError("add at least one product")
    s = FranchiseSupply(number=next_number(session, FranchiseSupply, "FS"), franchise_id=franchise.id,
                        note=_clean(note, 300), created_by=user_id)
    with txn() as t:
        session.add(s)
        session.flush()
        sub = tax = cost = 0.0
        for p, q, price, rate, tx in rows:
            unit_cost = float(p.cost or 0.0)
            ln = FranchiseSupplyLine(supply_id=s.id, product_id=p.id, qty=q, unit_price=price, tax_rate=rate,
                                     tax=tx, unit_cost=unit_cost)
            session.add(ln)
            mv = StockMove(product_id=p.id, shop_id=ho.id, qty=-q, unit_cost=unit_cost, reason="franchise_supply",
                           ref_type="franchise_supply", ref_id=s.id, ref_uuid=s.uuid,
                           note=f"{s.number} to {franchise.name}"[:200])
            session.add(mv)
            session.flush()
            capture(session, ln, "insert", t)
            capture(session, mv, "insert", t)
            sub += q * price
            tax += tx
            cost += q * unit_cost
        s.subtotal, s.tax, s.total, s.cost_total = round(sub, 2), round(tax, 2), round(sub + tax, 2), round(cost, 2)
        je = [(RECEIVABLE, s.total, 0)]
        if s.subtotal > 0.009:
            je.append(("4000", 0, s.subtotal))
        if s.tax > 0.009:
            je.append(("2200", 0, s.tax))
        if s.cost_total > 0.009:
            je += [("5000", s.cost_total, 0), ("1300", 0, s.cost_total)]
        if s.total > 0.009 or s.cost_total > 0.009:
            accounting.post(session, f"Franchise supply {s.number} to {franchise.name}", je,
                            source="franchise_supply", ref_type="franchise_supply", ref_id=s.id, ref_uuid=s.uuid,
                            shop_id=ho.id, user_id=user_id or 0)
        capture(session, s, "insert", t)
    ship(session, kind="franchise", ref_id=s.id, from_name=ho.name, to_name=franchise.name,
         courier=courier, courier_ref=courier_ref)
    return s


def supply_lines(session: Session, s: FranchiseSupply) -> list[dict]:
    return [{"l": ln, "p": session.get(Product, ln.product_id)} for ln in session.execute(
        select(FranchiseSupplyLine).where(FranchiseSupplyLine.supply_id == s.id)
        .order_by(FranchiseSupplyLine.id)).scalars()]


def cancel_supply(session: Session, s: FranchiseSupply, *, why: str, user_id: int | None) -> None:
    """A parcel not yet received goes back into head office stock; the bill is undone."""
    sh = shipment_of(session, "franchise", s.id)
    if s.status == "cancelled":
        raise ValueError("this bill is already cancelled")
    if sh is not None and sh.status == "received":
        raise ValueError("the franchise has received these goods: take them back as a return instead")
    why = _clean(why, 200)
    if not why:
        raise ValueError("say why it is cancelled")
    from .stock_requests import head_office_shop
    ho = head_office_shop(session)
    with txn() as t:
        for x in supply_lines(session, s):
            mv = StockMove(product_id=x["l"].product_id, shop_id=ho.id, qty=x["l"].qty, unit_cost=x["l"].unit_cost,
                           reason="franchise_supply_cancel", ref_type="franchise_supply", ref_id=s.id,
                           ref_uuid=s.uuid, note=f"{s.number} cancelled"[:200])
            session.add(mv)
            session.flush()
            capture(session, mv, "insert", t)
        je = [(RECEIVABLE, 0, s.total)]
        if s.subtotal > 0.009:
            je.append(("4000", s.subtotal, 0))
        if s.tax > 0.009:
            je.append(("2200", s.tax, 0))
        if s.cost_total > 0.009:
            je += [("1300", s.cost_total, 0), ("5000", 0, s.cost_total)]
        if s.total > 0.009 or s.cost_total > 0.009:
            accounting.post(session, f"Franchise supply {s.number} cancelled: {why}", je,
                            source="franchise_supply", ref_type="franchise_supply", ref_id=s.id, ref_uuid=s.uuid,
                            shop_id=ho.id, user_id=user_id or 0)
        s.status = "cancelled"
        s.note = (s.note + " · " if s.note else "") + "Cancelled: " + why
        capture(session, s, "update", t)
        cancelled(session, sh, why, t)


def pay(session: Session, f: Franchise, *, amount, method: str, ref: str = "", note: str = "",
        user_id: int | None = None) -> FranchisePayment:
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("enter the amount received")
    if amount <= 0:
        raise ValueError("enter the amount received")
    if method not in PAY_METHODS:
        raise ValueError("pick how it was paid")
    p = FranchisePayment(franchise_id=f.id, amount=amount, method=method, ref=_clean(ref, 80),
                         note=_clean(note, 200), created_by=user_id)
    from .stock_requests import head_office_shop
    with txn() as t:
        session.add(p)
        session.flush()
        accounting.post(session, f"Payment from franchise {f.name}" + (f" ({p.ref})" if p.ref else ""),
                        [(_PAY_ACCOUNT[method], amount, 0), (RECEIVABLE, 0, amount)], source="franchise_payment",
                        ref_type="franchise_payment", ref_id=p.id, ref_uuid=p.uuid,
                        shop_id=head_office_shop(session).id, user_id=user_id or 0)
        capture(session, p, "insert", t)
    return p


def balances(session: Session) -> dict[int, dict]:
    """Per franchise: billed, paid and still owed."""
    billed = dict(session.execute(select(FranchiseSupply.franchise_id, func.sum(FranchiseSupply.total))
                                  .where(FranchiseSupply.status != "cancelled")
                                  .group_by(FranchiseSupply.franchise_id)).all())
    paid = dict(session.execute(select(FranchisePayment.franchise_id, func.sum(FranchisePayment.amount))
                                .group_by(FranchisePayment.franchise_id)).all())
    out = {}
    for fid in set(billed) | set(paid):
        b, p = round(float(billed.get(fid) or 0), 2), round(float(paid.get(fid) or 0), 2)
        out[fid] = {"billed": b, "paid": p, "owed": round(b - p, 2)}
    return out


def confirm_by_link(session: Session, sh: Shipment, *, name: str, problem: str = "") -> None:
    """The franchise says the parcel arrived, from its tracking link."""
    if sh.kind != "franchise":
        raise ValueError("this parcel is received by the shop in the app")
    if sh.status == "cancelled":
        raise ValueError("this parcel was cancelled")
    if sh.status == "received":
        raise ValueError("this parcel is already marked received")
    name = _clean(name, 120)
    if not name:
        raise ValueError("enter your name")
    received(session, sh, by=name, problem=problem)
    if _clean(problem, 300):
        from . import notices
        from .stock_requests import head_office_shop
        s = session.get(FranchiseSupply, sh.ref_id)
        notices.post(session, shop_id=head_office_shop(session).id, kind="warn",
                     title=f"Franchise reported a problem with {s.number if s else sh.code}",
                     body=f"{sh.to_name}: {_clean(problem, 300)}", link="/head-office#franchises")


# ------------------------------------------------- problems and courier claims
PROBLEM_LABEL = {"open": "To chase", "claimed": "Claimed from the courier", "recovered": "Courier paid",
                 "found": "Found", "written_off": "Written off"}
CLAIM_METHODS = ("bank", "upi", "cash", "cheque")


def add_problem(session: Session, *, kind: str, shop_id: int, from_shop: int | None, shipment: Shipment | None,
                transfer_id: int | None = None, order_id: int | None = None, product_id: int | None = None,
                qty: float = 0.0, value: float = 0.0, damage_id: int | None = None, note: str = "",
                user_id: int | None = None) -> ParcelProblem:
    pp = ParcelProblem(kind=kind if kind in ("damaged", "missing") else "damaged", shop_id=shop_id,
                       from_shop=from_shop, shipment_id=shipment.id if shipment else None, transfer_id=transfer_id,
                       order_id=order_id, product_id=product_id, qty=float(qty or 0), value=round(float(value or 0), 2),
                       damage_id=damage_id, note=_clean(note, 300), created_by=user_id)
    with txn() as t:
        session.add(pp)
        session.flush()
        capture(session, pp, "insert", t)
    return pp


def _close(session: Session, pp: ParcelProblem, status: str, outcome: str, user_id: int | None, t) -> None:
    pp.status, pp.outcome = status, _clean(outcome, 300)
    pp.closed_by, pp.closed_at = user_id, datetime.utcnow()
    capture(session, pp, "update", t)


def claim(session: Session, pp: ParcelProblem, *, amount, ref: str, user_id: int | None) -> None:
    """Head office files a claim with the courier for what was damaged or lost."""
    if pp.status != "open":
        raise ValueError("this problem is already dealt with")
    try:
        amount = round(float(amount or 0), 2)
    except (TypeError, ValueError):
        raise ValueError("enter the amount claimed as a number")
    if amount <= 0:
        raise ValueError("enter the amount claimed from the courier")
    with txn() as t:
        pp.status, pp.claim_amount, pp.claim_ref = "claimed", amount, _clean(ref, 80)
        pp.claimed_at = datetime.utcnow()
        capture(session, pp, "update", t)


def claim_paid(session: Session, pp: ParcelProblem, *, amount, method: str, user_id: int | None) -> None:
    """The courier paid the claim: the money comes in and lowers the loss
    already booked for the damaged or lost goods."""
    from . import damages
    if pp.status != "claimed":
        raise ValueError("file the claim with the courier first")
    try:
        amount = round(float(amount or 0), 2)
    except (TypeError, ValueError):
        raise ValueError("enter the amount received as a number")
    if amount <= 0:
        raise ValueError("enter the amount the courier paid")
    if method not in CLAIM_METHODS:
        raise ValueError("pick how the courier paid")
    with txn() as t:
        pp.recovered = amount
        accounting.post(session, f"Courier claim {pp.claim_ref or ''} for parcel problem {pp.id}".replace("  ", " "),
                        [("1100" if method == "cash" else "1120", amount, 0), (damages.SHRINKAGE_ACC, 0, amount)],
                        source="courier_claim", ref_type="parcel_problem", ref_id=pp.id, ref_uuid=pp.uuid,
                        shop_id=shop_supply.loss_is_at(session, pp), user_id=user_id or 0)
        _close(session, pp, "recovered", f"Courier paid {amount:.2f} by {method}", user_id, t)
    if pp.damage_id:
        damages.write_off(session, pp.damage_id, user_id)


def claim_refused(session: Session, pp: ParcelProblem, *, why: str, user_id: int | None) -> None:
    from . import damages
    if pp.status != "claimed":
        raise ValueError("this problem has no claim with the courier")
    with txn() as t:
        _close(session, pp, "written_off", "Courier refused the claim: " + (_clean(why, 200) or "no reason given"),
               user_id, t)
    if pp.damage_id:
        damages.write_off(session, pp.damage_id, user_id)


def found(session: Session, pp: ParcelProblem, *, user_id: int | None) -> None:
    """The missing goods turned up at the shop: they come back into its stock."""
    from . import damages
    if pp.status not in ("open", "claimed") or pp.kind != "missing" or not pp.damage_id:
        raise ValueError("only missing goods can be found")
    damages.recover(session, pp.damage_id, user_id)
    with txn() as t:
        _close(session, pp, "found", "Found and taken back into stock", user_id, t)


def write_off(session: Session, pp: ParcelProblem, *, why: str, user_id: int | None) -> None:
    from . import damages
    if pp.status not in ("open", "claimed"):
        raise ValueError("this problem is already dealt with")
    with txn() as t:
        _close(session, pp, "written_off", _clean(why, 200) or "Written off", user_id, t)
    if pp.damage_id:
        damages.write_off(session, pp.damage_id, user_id)


# ------------------------------------------------------ glasses coming back
def return_parcel(session: Session, order: SalesOrder) -> Shipment | None:
    """The parcel taking an order's damaged glasses back to head office."""
    return shipment_of(session, "return", order.id)


def return_pending(session: Session, order_id: int | None) -> Shipment | None:
    sh = shipment_of(session, "return", order_id)
    return sh if sh is not None and sh.status in ("packed", "in_transit") else None


def start_return(session: Session, order: SalesOrder, *, shop_name: str, ho_name: str) -> Shipment:
    return ship(session, kind="return", ref_id=order.id, from_name=shop_name, to_name=ho_name)


def to_chase(session: Session) -> dict:
    """What head office must chase: problems on parcels, glasses on their way
    back from a shop, and suppliers that are late or sent only part."""
    from datetime import date
    problems = list(session.execute(select(ParcelProblem).where(ParcelProblem.status.in_(("open", "claimed")))
                                    .order_by(ParcelProblem.id)).scalars())
    returns = list(session.execute(select(Shipment).where(Shipment.kind == "return",
                                                          Shipment.status.in_(("packed", "in_transit")))
                                   .order_by(Shipment.id)).scalars())
    today = date.today()
    suppliers = []
    for po in session.execute(select(PurchaseOrder).where(PurchaseOrder.status.in_(("submitted", "partial")))
                              .order_by(PurchaseOrder.expected_date)).scalars():
        late = bool(po.expected_date and po.expected_date.date() < today)
        if po.status == "partial" or late:
            suppliers.append({"po": po, "late": late, "days": (today - po.expected_date.date()).days if late else 0})
    return {"problems": problems, "returns": returns, "suppliers": suppliers,
            "count": len(problems) + len(returns) + len(suppliers)}
