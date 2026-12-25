"""Sales/POS service: create sales with stock moves, serials, payments,
journals, commissions. Runs identically on shop or HQ node."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import (CreditNote, Customer, Payment, Product, Receivable, Sale, SaleLine,
                      Serial, Shift, StockMove)
from . import accounting, pricing
from .common import next_number, stock_on_hand
from .sync_capture import capture, txn
from .tax_categories import Lookup


def _branch_code(session: Session) -> str:
    """Bills made on the main computer start HQ-; a shop computer's start with
    its shop code, so each computer has its own series."""
    from .node import shop_code
    return shop_code()


_RX_FIELDS = ("eye", "sph", "cyl", "axis", "add", "dia", "bc")


def _rx_fields(rx: dict | None) -> dict:
    """Map a POS cart rx dict onto SaleLine rx_* columns."""
    if not rx:
        return {}
    out = {}
    for f in _RX_FIELDS:
        v = rx.get(f)
        if f == "eye":
            out["rx_eye"] = str(v or "")[:4]
        else:
            try:
                out[f"rx_{f}"] = float(v) if v not in (None, "") else None
            except (TypeError, ValueError):
                out[f"rx_{f}"] = None
    return out


def create_sale(
    session: Session,
    *,
    shop_id: int,
    cashier_id: int,
    items: list[dict],                 # [{product_id, qty, unit_price, discount, serial_id?, incl_tax?}]
    payments: list[dict],              # [{method, amount, reference}]
    customer_id: int | None = None,
    prescription_id: int | None = None,
    discount: float = 0.0,
    ref_sale_id: int | None = None,    # for refunds
    when: datetime | None = None,      # backdating for imports/demo data
    seller_id: int | None = None,      # staff salesperson for attribution
    freelancer_id: int | None = None,  # external promoter for attribution
    consultant_id: int | None = None,  # lens consultant who helped the customer
) -> Sale:
    with txn() as t:
        sale = Sale(
            shop_id=shop_id, cashier_id=cashier_id, customer_id=customer_id,
            prescription_id=prescription_id, ref_sale_id=ref_sale_id,
            seller_id=seller_id, freelancer_id=freelancer_id, consultant_id=consultant_id,
            created_at=when or datetime.utcnow(),
            number=next_number(session, Sale, _branch_code(session).upper(), tag=False),
        )
        session.add(sale)
        session.flush()

        subtotal = cost_total = tax_total = 0.0
        goods_subtotal = svc_subtotal = 0.0
        _last_line: SaleLine | None = None
        # the bill discount (and loyalty redeemed) is shared over the lines
        # before GST, so it lowers the tax: each line's discount includes its share
        prods, nets = [], []
        for it in items:
            p = session.get(Product, it["product_id"])
            if not p:
                raise ValueError(f"product {it['product_id']} missing")
            prods.append(p)
            q = float(it.get("qty", 1))
            pr = float(it.get("unit_price", p.price))
            nets.append(max(q * pr - float(it.get("discount", 0.0)), 0.0))
        shares = pricing.spread_bill_discount(nets, discount)
        hsn = Lookup(session)
        for it, p, share in zip(items, prods, shares):
            qty = float(it.get("qty", 1))
            price = float(it.get("unit_price", p.price))
            # optional per-line tax override (e.g. delivery from a sales order
            # whose line was quoted zero-rated)
            rate = it.get("tax_rate")
            rate = float(rate) if rate is not None else p.tax_rate
            # the price is the MRP, GST included, unless the line was agreed before that
            incl = bool(it.get("incl_tax", True))
            amt = pricing.amounts(qty, price, float(it.get("discount", 0.0)) + share, rate, incl)
            line_disc, line_sub, line_tax = amt["disc"], amt["net"], amt["tax"]
            is_service = p.kind == "service"
            unit_cost = 0.0 if is_service else (
                float(it.get("unit_cost", 0.0)) or _move_cost(session, p, shop_id, qty))
            line_cost = 0.0 if is_service else unit_cost * qty

            _sl = SaleLine(
                sale_id=sale.id, product_id=p.id, qty=qty,
                unit_price=price, discount=line_disc,
                tax_rate=rate, incl_tax=incl, unit_cost=unit_cost,
                serial_id=it.get("serial_id"),
                note=str(it.get("note", "") or "")[:160],
                hsn_code=(str(it.get("hsn_code") or "") or hsn.hsn(p))[:12],
                **_rx_fields(it.get("rx")),
            )
            session.add(_sl)
            session.flush()
            capture(session, _sl, "insert", t)
            _last_line = _sl
            if ref_sale_id is None and not is_service:
                _sm = StockMove(
                    product_id=p.id, shop_id=shop_id, qty=-qty,
                    unit_cost=unit_cost, reason="sale",
                    ref_type="sale", ref_id=sale.id, ref_uuid=sale.uuid,
                    moved_at=when or datetime.utcnow(),
                )
                session.add(_sm)
                session.flush()
                capture(session, _sm, "insert", t)
                if it.get("serial_id"):
                    s = session.get(Serial, it["serial_id"])
                    if s:
                        s.status = "sold"
                        s.sale_id = sale.id
                        capture(session, s, "update", t)
                # over-sold at POS ('sell anyway / backorder' path): record
                # the shortfall so procurement can raise POs for it
                session.flush()  # the -qty move must be visible to stock_on_hand
                on_hand = stock_on_hand(session, p.id, shop_id)
                if on_hand < -0.009 and not it.get("skip_backorder"):
                    from . import backorders as bo_svc
                    shortfall = min(qty, -on_hand)
                    bo_svc.record_backorders(session, sale, _last_line, shop_id,
                                             shortfall)
            if is_service:
                svc_subtotal += line_sub
            else:
                goods_subtotal += line_sub
            subtotal += line_sub
            tax_total += line_tax
            cost_total += line_cost

        # sale.discount records the bill-level part only; it is already inside
        # the line discounts and the subtotal (the taxable value)
        sale.discount = round(sum(shares), 2)
        sale.subtotal = round(subtotal, 2)
        sale.tax = round(tax_total, 2)
        sale.total = round(sale.subtotal + sale.tax, 2)
        sale.cost_total = round(cost_total, 2)

        paid = 0.0
        norm_pays: list[tuple[str, float]] = []
        credit_tender = 0.0
        for pay in payments:
            amt = round(float(pay["amount"]), 2)
            if pay["method"] == "credit":
                # "Credit" means charge the customer's account — it is not a
                # settled tender; the outstanding becomes AR below. Recording
                # it as paid left the journal with no debit side and 500'd
                # the checkout.
                credit_tender += amt
                continue
            norm_pays.append((pay["method"], amt))
            paid += amt
        # normalize: overpayment -> change returned from cash tender first,
        # then from later tenders; underpayment -> remainder becomes AR
        overpay = round(paid - sale.total, 2)
        if overpay > 0.009 and norm_pays:
            order = sorted(range(len(norm_pays)),
                           key=lambda i: 0 if norm_pays[i][0] == "cash" else 1)
            for i in order:
                if overpay <= 0.009:
                    break
                method, amt = norm_pays[i]
                cut = min(amt, overpay)
                norm_pays[i] = (method, round(amt - cut, 2))
                overpay = round(overpay - cut, 2)
            norm_pays = [(m, a) for m, a in norm_pays if a > 0.009]
            paid = round(sum(a for _, a in norm_pays), 2)
        for method, amt in norm_pays:
            _pay = Payment(sale_id=sale.id, method=method, amount=amt)
            session.add(_pay)
            session.flush()
            capture(session, _pay, "insert", t)
        if credit_tender > 0.009:
            _cpay = Payment(sale_id=sale.id, method="credit",
                            amount=round(credit_tender, 2))
            session.add(_cpay)
            session.flush()
            capture(session, _cpay, "insert", t)
        methods_used = list(dict.fromkeys([m for m, _ in norm_pays] + (["credit"] if (credit_tender > 0.009 or sale.total - paid > 0.009) else [])))
        if len(methods_used) == 1:
            sale.payment_method = methods_used[0]
        elif len(methods_used) > 1:
            sale.payment_method = "mixed" 

        # ---------------- accounting
        cash = round(sum(a for m, a in norm_pays if m == "cash"), 2)
        card = round(sum(a for m, a in norm_pays if m in ("card", "transfer", "upi", "wallet")), 2)
        credit = round(sale.total - paid, 2)
        # cost-center dims: goods lines -> the shop's center, service lines
        # -> the clinic center; asset lines (cash/card/AR) stay undimensioned
        from ..models import CostCenter
        cc_map = {c.code: c.id for c in session.execute(select(CostCenter)).scalars()}
        shop_cc = cc_map.get(f"CC-SH{shop_id}")
        clinic_cc = cc_map.get("CC-CL")
        # goods revenue -> 4000, service revenue -> 4100
        goods_share = round(goods_subtotal, 2)  # lines already net of the bill discount
        goods_share = min(goods_share, sale.subtotal)
        svc_share = round(sale.subtotal - goods_share, 2)
        lines = []
        if cash > 0:
            lines.append(("1100", cash, 0))
        if card > 0:
            lines.append(("1110", card, 0))
        if credit > 0.009:
            lines.append(("1200", credit, 0))
            _rec = Receivable(
                customer_id=customer_id or 0, sale_id=sale.id,
                number=sale.number, amount=credit,
                status="open",
            )
            session.add(_rec)
            session.flush()
            capture(session, _rec, "insert", t)
        if goods_share > 0.009:
            lines.append(("4000", 0, goods_share, shop_cc, None))
        if svc_share > 0.009:
            lines.append(("4100", 0, svc_share, clinic_cc, None))
        lines.append(("2200", 0, sale.tax))
        if sale.cost_total > 0.009:
            # Service lines have 0 unit_cost, so all COGS belongs to the shop cost center
            lines.append(("5000", sale.cost_total, 0, shop_cc, None))
            lines.append(("1300", 0, sale.cost_total))
        accounting.post(
            session, f"Sale {sale.number}", lines, source="sale",
            ref_type="sale", ref_id=sale.id, ref_uuid=sale.uuid,
            shop_id=shop_id, user_id=cashier_id, date=when,
        )

        # ---------------- commission (staff / freelancer)
        if ref_sale_id is None:
            _maybe_commission(session, sale)
        # ---------------- loyalty points on every real purchase
        if ref_sale_id is None and (sale.status or "completed") == "completed":
            from .clinical import earn_loyalty
            earn_loyalty(session, sale)
        session.flush()
        capture(session, sale, "insert", t)
    return sale


SALESMAN_ROLES = ("sales", "manager", "consultant", "optometrist")
CONSULTANT_ROLES = ("consultant", "optometrist", "sales", "manager")


def sale_team(session: Session) -> dict:
    """Staff to pick as salesman and as lens consultant."""
    from ..models import Staff
    rows = session.execute(select(Staff).where(Staff.active == True)  # noqa: E712
                           .order_by(Staff.name)).scalars().all()
    return {"sellers": [s for s in rows if s.role in SALESMAN_ROLES],
            # people whose job it is come first
            "consultants": sorted((s for s in rows if s.role in CONSULTANT_ROLES),
                                  key=lambda s: s.role not in ("consultant", "optometrist"))}


def staff_named(session: Session, name) -> int | None:
    """The one active staff member with this name, so a salesman typed on a
    bill still counts in the staff's sales; None when nobody or several match."""
    from ..models import Staff
    want = " ".join(str(name or "").split()).lower()
    if not want:
        return None
    hits = [s.id for s in session.execute(select(Staff).where(Staff.active == True)).scalars()  # noqa: E712
            if " ".join(s.name.split()).lower() == want]
    return hits[0] if len(hits) == 1 else None


def staff_pick(session: Session, raw) -> int | None:
    """A staff member chosen on a form; blank is none."""
    from ..models import Staff
    raw = str(raw if raw is not None else "").strip()
    if not raw or raw in ("0", "None"):
        return None
    st = session.get(Staff, int(raw)) if raw.isdigit() else None
    if not st:
        raise ValueError("pick the salesman or lens consultant again")
    return st.id


def _move_cost(session: Session, product: Product, shop_id: int, qty: float) -> float:
    """Cost for outgoing qty: last known unit cost from ledger, fallback avg."""
    from sqlalchemy import select
    from ..models import StockMove
    last = session.execute(
        select(StockMove).where(
            StockMove.product_id == product.id,
            StockMove.qty > 0,
        ).order_by(StockMove.moved_at.desc()).limit(1)
    ).scalar_one_or_none()
    if last and last.unit_cost:
        return last.unit_cost
    p = session.get(Product, product.id)
    return p.cost if p else 0.0


def _maybe_commission(session: Session, sale: Sale) -> None:
    """Commission engine (phase 5).

    Attribution rules:
    - freelancer (external promoter): incentive = rate × sale subtotal
      (ex-tax), kind="promo", paid out via the Freelancers page;
    - named seller (staff): commission = rate × gross margin of the sale,
      kind="sale";
    - no seller named: fall back to shop-wide sharing among active staff
      with a rate > 0 (legacy behaviour, keeps counter sales working).
    Purchasers earn separately on GRN value (see services.purchasing).
    """
    from ..models import Commission, Freelancer, Staff
    month = sale.created_at.strftime("%Y-%m")

    if sale.freelancer_id:
        fr = session.get(Freelancer, sale.freelancer_id)
        if fr and fr.active and fr.commission_rate > 0:
            session.add(Commission(
                staff_id=fr.id, payee_type="freelancer", kind="promo",
                sale_id=sale.id, shop_id=sale.shop_id,
                amount=round(sale.subtotal * fr.commission_rate, 2),
                month=month, note=f"Promotion — {fr.name}"))

    share = round(sale.subtotal - sale.cost_total, 2)
    if share <= 0:
        return  # nothing to share on loss-making / zero-margin sales

    if sale.seller_id:
        st = session.get(Staff, sale.seller_id)
        if st and st.active and st.commission_rate > 0:
            session.add(Commission(
                staff_id=st.id, payee_type="staff", kind="sale",
                sale_id=sale.id, shop_id=sale.shop_id,
                amount=round(share * st.commission_rate, 2),
                month=month, note=f"Sale by {st.name}"))
            return  # named seller takes it — no shop-wide split
    # fallback: everyone active with a rate shares the margin
    staff = session.execute(
        select(Staff).where(Staff.shop_id == sale.shop_id, Staff.active == True)  # noqa: E712
    ).scalars().all()
    for st in staff:
        if st.commission_rate > 0:
            session.add(Commission(
                staff_id=st.id, payee_type="staff", kind="sale",
                sale_id=sale.id, shop_id=sale.shop_id,
                amount=round(share * st.commission_rate, 2),
                month=month, note="Shop-wide share"))


def bill_disc_in_lines(session: Session, sale: Sale) -> bool:
    """True when the sale's bill discount is already inside its line discounts
    (sales made since discounts come off before GST)."""
    nets = sum(pricing.line_amounts(l)["net"] for l in session.execute(select(SaleLine).where(
                   SaleLine.sale_id == sale.id)).scalars())
    return abs(round(nets, 2) - round(sale.subtotal or 0, 2)) < 0.05


def refund_tenders(session: Session, sale: Sale, total: float) -> tuple[float, dict[str, float]]:
    """How a refund goes back: first off whatever the customer still owes on
    the sale, then by the ways the sale was paid, advances included.
    Returns (taken off the debt, {method: amount})."""
    from ..models import CustomerAdvance
    from .orders import sale_due
    off_debt = round(min(sale_due(session, sale), total), 2)
    left = round(total - off_debt, 2)
    paid: dict[str, float] = {}
    for p in session.execute(select(Payment).where(
            Payment.sale_id == sale.id, Payment.method != "credit").order_by(Payment.id)).scalars():
        paid[p.method or "cash"] = paid.get(p.method or "cash", 0.0) + (p.amount or 0.0)
    for a in session.execute(select(CustomerAdvance).where(
            CustomerAdvance.sale_id == sale.id).order_by(CustomerAdvance.id)).scalars():
        paid[a.method or "cash"] = paid.get(a.method or "cash", 0.0) + (a.applied or 0.0)
    back: dict[str, float] = {}
    for method, amount in paid.items():
        take = round(min(amount, left), 2)
        if take > 0.004:
            back[method] = take
            left = round(left - take, 2)
    if left > 0.004:
        back["cash"] = round(back.get("cash", 0.0) + left, 2)
    return off_debt, back


def refund_sale(session: Session, sale_id: int, cashier_id: int,
                items: list[dict] | None = None) -> Sale:
    """Full or partial refund: reverses revenue, GST, COGS, stock, serials, and
    the money, the way it was paid (see refund_tenders)."""
    orig = session.get(Sale, sale_id)
    if not orig:
        raise ValueError("sale not found")
    if orig.status == "refunded":
        raise ValueError("This sale has already been refunded.")
    if orig.ref_sale_id:
        raise ValueError("This is itself a refund, so there is nothing to give back.")
    if session.execute(select(CreditNote.id).where(CreditNote.sale_id == orig.id).limit(1)).first():
        raise ValueError("A credit note has already been given on this sale. "
                         "Give back the rest from Credit Notes / Returns.")
    if items is None:
        items = [
            {"product_id": l.product_id, "qty": l.qty, "unit_price": l.unit_price,
             "discount": l.discount, "tax_rate": l.tax_rate, "incl_tax": l.incl_tax,
             "unit_cost": l.unit_cost, "serial_id": l.serial_id, "hsn_code": l.hsn_code}
            for l in session.execute(
                select(SaleLine).where(SaleLine.sale_id == sale_id)
            ).scalars()
        ]
    with txn() as t:
        refund = Sale(
            shop_id=orig.shop_id, cashier_id=cashier_id, customer_id=orig.customer_id,
            prescription_id=orig.prescription_id, ref_sale_id=orig.id,
            payment_method="cash", status="refunded",
            created_at=datetime.utcnow(),
            number=next_number(session, Sale, _branch_code(session).upper(), tag=False),
        )
        session.add(refund)
        session.flush()

        subtotal = tax_total = cost_total = 0.0
        for it in items:
            p = session.get(Product, it["product_id"])
            if not p:
                continue
            qty = abs(float(it.get("qty", 1)))
            price = float(it.get("unit_price", p.price))
            rate = float(it["tax_rate"]) if it.get("tax_rate") is not None else p.tax_rate
            incl = bool(it.get("incl_tax", True))
            amt = pricing.amounts(qty, price, float(it.get("discount", 0.0)), rate, incl)
            line_disc, line_sub, line_tax = amt["disc"], amt["net"], amt["tax"]
            is_service = p.kind == "service"
            unit_cost = 0.0 if is_service else float(it.get("unit_cost", 0.0) or p.cost)
            line_cost = 0.0 if is_service else unit_cost * qty
            session.add(SaleLine(
                sale_id=refund.id, product_id=p.id, qty=qty,
                unit_price=price, discount=line_disc, tax_rate=rate, incl_tax=incl,
                unit_cost=unit_cost, serial_id=it.get("serial_id"),
                hsn_code=(str(it.get("hsn_code") or "") or Lookup(session).hsn(p))[:12],
            ))
            if not is_service:
                session.add(StockMove(
                    product_id=p.id, shop_id=orig.shop_id,
                    qty=qty, unit_cost=unit_cost,
                    reason="refund", ref_type="sale", ref_id=refund.id, ref_uuid=refund.uuid,
                ))
                if it.get("serial_id"):
                    ser = session.get(Serial, it["serial_id"])
                    if ser:
                        ser.status = "in_stock"
                        ser.sale_id = None
            subtotal += line_sub
            tax_total += line_tax
            cost_total += line_cost

        # Older sales kept the bill discount out of the lines (and taxed it):
        # take it off a full refund of those. Newer sales carry it per line.
        if orig.discount and subtotal > 0 and not bill_disc_in_lines(session, orig):
            subtotal = max(subtotal - orig.discount, 0.0)
        refund.subtotal = round(subtotal, 2)
        refund.tax = round(tax_total, 2)
        refund.total = round(refund.subtotal + refund.tax, 2)
        refund.cost_total = round(cost_total, 2)
        off_debt, back = refund_tenders(session, orig, refund.total)
        orig.status = "refunded"

        if refund.total > 0.009:
            for method, amount in back.items():
                session.add(Payment(sale_id=refund.id, method=method, amount=amount))
            refund.payment_method = ("credit" if not back else
                                     next(iter(back)) if len(back) == 1 and not off_debt else "mixed")
            if off_debt:
                rec = session.execute(select(Receivable).where(
                    Receivable.sale_id == orig.id).limit(1)).scalar_one_or_none()
                if rec:
                    # the goods came back, so this part is no longer owed
                    rec.amount = round(rec.amount - off_debt, 2)
                    if rec.paid >= rec.amount - 0.009:
                        rec.status = "paid"
                    session.flush()
                    capture(session, rec, "update", t)
            from ..models import CostCenter
            cc_map = {c.code: c.id for c in session.execute(select(CostCenter)).scalars()}
            shop_cc = cc_map.get(f"CC-SH{orig.shop_id}")
            je_lines = [("4050", refund.subtotal, 0, shop_cc, None)]
            if refund.tax > 0.009:
                je_lines.append(("2200", refund.tax, 0))
            from .orders import PAY_ACC
            by_acc: dict[str, float] = {"1200": off_debt} if off_debt else {}
            for method, amount in back.items():
                acc = PAY_ACC.get(method, "1100")
                by_acc[acc] = round(by_acc.get(acc, 0.0) + amount, 2)
            je_lines += [(acc, 0, amount) for acc, amount in by_acc.items()]
            if refund.cost_total > 0.009:
                je_lines.append(("1300", refund.cost_total, 0))
                je_lines.append(("5000", 0, refund.cost_total, shop_cc, None))
            accounting.post(
                session, f"Refund {refund.number} for {orig.number}", je_lines,
                source="refund", ref_type="sale", ref_id=refund.id, ref_uuid=refund.uuid,
                shop_id=orig.shop_id, user_id=cashier_id,
            )
        session.flush()
        capture(session, refund, "insert", t)
        capture(session, orig, "update", t)
    return refund


def open_shift(session: Session, shop_id: int, cashier_id: int, opening_float: float) -> Shift:
    sh = Shift(shop_id=shop_id, cashier_id=cashier_id, opening_float=opening_float)
    session.add(sh)
    session.flush()
    # Check under SQLite's write lock, including simultaneous open requests.
    if session.scalar(select(Shift.id).where(Shift.shop_id == shop_id, Shift.status == "open",
                                             Shift.id != sh.id).limit(1)):
        raise ValueError("A shift is already open for this shop. Refresh the page.")
    return sh


def shift_cash(session: Session, sh: Shift) -> float:
    """Net customer cash through a shop's drawer during a shift.

    Read from the cash account, so each movement counts once: the shift's own
    till sales, plus the other customer cash booked for the shop while the
    shift was open."""
    from sqlalchemy import and_, func, or_
    from ..models import Account, JournalEntry, JournalLine
    during = [JournalEntry.shop_id == sh.shop_id, JournalEntry.created_at >= sh.opened_at]
    if sh.closed_at:
        during.append(JournalEntry.created_at <= sh.closed_at)
    till_sales = select(Sale.id).where(Sale.shift_id == sh.id)
    return round(session.execute(
        select(func.sum(JournalLine.debit - JournalLine.credit))
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Account.code == "1100", or_(
            and_(JournalEntry.source == "sale", JournalEntry.ref_id.in_(till_sales)),
            and_(or_(JournalEntry.source.in_(accounting.COUNTER_CASH),
                     JournalEntry.ref_type == "receivable"), *during)))
    ).scalar() or 0.0, 2)


def close_shift(session: Session, shift_id: int, counted_cash: float) -> Shift:
    sh = session.get(Shift, shift_id)
    if not sh or sh.status != "open":
        raise ValueError("shift not open")
    # Acquire SQLite's write lock before counting, so a concurrent payment
    # either finishes before the count or sees the closed drawer.
    sh.status = "closed"
    session.flush()
    sh.closed_at = datetime.utcnow()
    sh.expected_cash = round(sh.opening_float + shift_cash(session, sh), 2)
    sh.counted_cash = round(counted_cash, 2)
    return sh


def attach_shift(session: Session, sale: Sale, shift_id: int | None) -> None:
    if shift_id:
        sh = session.get(Shift, shift_id)
        if sh and sh.status == "open":
            sale.shift_id = sh.id
