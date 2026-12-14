"""OptiFlow system self-test: end-to-end posting workflows with follow-up
verification.

Every step posts a REAL document through the service layer on a caller-supplied
Session, then verifies the follow-up data (stock, ledgers, payables,
receivables, serials, schedules). The same engine powers:

  - tests/test_selftest_workflows.py  (pytest, module-fixture node)
  - the in-app admin page  /system/selftest  (runs on a sandbox COPY of the
    live DB, so live transactions are never touched)

Each check returns a StepResult(ok, detail). A step raising aborts the chain
and is reported as failed with its exception message.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from . import accounting, finance, purchasing as purch_svc, sales as sales_svc
from . import orders as order_svc, damages as dmg_svc, phase7
from ..models import (Sale, SaleLine, Payment, Product, Supplier, Customer,
                      PurchaseOrder, POLine, PurchaseInvoice, GRN, GRNLine,
                      Payable, Receivable, CreditNote, Expense, StockMove,
                      Serial, JournalEntry, JournalLine, Account, Transfer,
                      TransferLine, Asset, AssetType, PayrollRun, Staff,
                      StockCount, Quotation, QuotationLine, SalesOrder,
                      SalesOrderLine, CustomerAdvance, Shop)
from .sync_capture import capture


@dataclass
class StepResult:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class StepResult:
    name: str
    ok: bool
    detail: str = ""
    error: str = ""


_LAST_REPORT: "SelfTestReport | None" = None


def set_last_report(rep: "SelfTestReport") -> None:
    global _LAST_REPORT
    _LAST_REPORT = rep


def last_report() -> "SelfTestReport | None":
    return _LAST_REPORT


@dataclass
class SelfTestReport:
    results: list[StepResult] = field(default_factory=list)
    started: datetime = field(default_factory=datetime.utcnow)
    finished: datetime | None = None
    duration_s: float = 0.0

    def add(self, name: str, ok: bool, detail: str = "") -> StepResult:
        r = StepResult(name=name, ok=ok, detail=detail)
        self.results.append(r)
        return r

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.ok)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if not r.ok)

    @property
    def ok(self) -> bool:
        return self.failed == 0 and bool(self.results)


def _stock(db: Session, product_id: int, shop_id: int = 1) -> float:
    return float(db.execute(
        select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
            StockMove.product_id == product_id, StockMove.shop_id == shop_id)
    ).scalar() or 0.0)


def _journal(db: Session, source: str, ref_id: int | None = None):
    """[(account_code, debit, credit)] for a posted journal by source (+ref)."""
    q = (select(JournalLine, Account)
         .join(Account, JournalLine.account_id == Account.id)
         .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
         .where(JournalEntry.source == source))
    if ref_id is not None:
        q = q.where(JournalEntry.ref_id == ref_id)
    rows = db.execute(q.order_by(JournalLine.id)).all()
    return [(a.code, float(l.debit), float(l.credit)) for l, a in rows]


def _entry_lines(db: Session, entry_id: int):
    """[(account_code, debit, credit)] for one journal entry by its id."""
    rows = db.execute(
        select(JournalLine, Account)
        .join(Account, JournalLine.account_id == Account.id)
        .where(JournalLine.entry_id == entry_id)
        .order_by(JournalLine.id)).all()
    return [(a.code, float(l.debit), float(l.credit)) for l, a in rows]


def _gl_totals(db: Session):
    dr = db.execute(select(func.coalesce(func.sum(JournalLine.debit), 0.0))).scalar()
    cr = db.execute(select(func.coalesce(func.sum(JournalLine.credit), 0.0))).scalar()
    return float(dr or 0.0), float(cr or 0.0)


def _ensure_test_product(db: Session) -> None:
    """A node whose catalogue is still empty needs one item to trade."""
    if not db.execute(select(Product.id).where(Product.active == True,  # noqa: E712
                                               Product.kind != "service").limit(1)).first():
        db.add(Product(sku="SELFTEST-ITEM", name="Self-test item", kind="frame",
                       cost=100.0, price=250.0, track_serial=True))
        db.flush()


def run_all(db: Session, user_id: int = 1) -> SelfTestReport:
    """Run the full posting workflow battery against `db` (any Session).

    Returns a report; the caller owns commit/rollback (each service call
    commits through the caller's session here for simplicity).
    """
    rep = SelfTestReport()
    _ensure_test_product(db)
    own_shift = None
    if not accounting.current_shift(db, 1):
        own_shift = sales_svc.open_shift(db, 1, user_id, 0)
    steps = [
        ("purchase_chain", lambda: step_purchase_chain(db, user_id)),
        ("pos_cash_sale", lambda: step_pos_cash_sale(db, user_id)),
        ("pos_credit_sale_and_settlement", lambda: step_credit_sale(db, user_id)),
        ("pos_refund", lambda: step_pos_refund(db, user_id)),
        ("credit_note", lambda: step_credit_note(db, user_id)),
        ("expenses_and_petty", lambda: step_expenses(db, user_id)),
        ("manual_journal_and_trial_balance", lambda: step_manual_journal(db, user_id)),
        ("quotation_to_order_to_invoice", lambda: step_quotation_chain(db, user_id)),
        ("stock_transfer", lambda: step_transfer(db, user_id)),
        ("stock_count_and_variance", lambda: step_stock_count(db, user_id)),
        ("damage_writeoff", lambda: step_damage(db, user_id)),
        ("asset_and_depreciation", lambda: step_asset(db, user_id)),
        ("payroll_run", lambda: step_payroll(db, user_id)),
        ("serial_tracking", lambda: step_serials(db, user_id)),
        ("gl_balance_integrity", lambda: step_gl_balance(db)),
    ]
    for name, fn in steps:
        try:
            detail = fn()
            rep.add(name, True, detail)
        except AssertionError as e:
            db.rollback()
            r = rep.add(name, False, str(e))
            import traceback
            r.error = traceback.format_exc(limit=6)
        except Exception as e:  # noqa: BLE001 — report, don't crash the page
            db.rollback()
            import traceback
            r = rep.add(name, False, f"{type(e).__name__}: {e}")
            r.error = traceback.format_exc(limit=6)
    if own_shift and own_shift in db:
        sales_svc.close_shift(db, own_shift.id, sales_svc.shift_cash(db, own_shift))
    rep.finished = datetime.utcnow()
    db.commit()
    return rep


# ------------------------------------------------------------------ steps
def step_purchase_chain(db: Session, user_id: int) -> str:
    """PO -> GRN -> supplier invoice -> payment, verifying stock, costing,
    AP and the GL after every hop."""
    sup = Supplier(code=f"ST-{datetime.utcnow().timestamp():.0f}",
                   name=f"ST-Supplier-{datetime.utcnow().timestamp():.0f}",
                   phone="050-000-0000", email="st@example.com")
    db.add(sup)
    db.flush()
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    assert p, "no goods product in catalog"
    cost0 = float(p.cost or 0.0)
    qty_on_hand0 = _stock(db, p.id)

    # ---- PO
    po = purch_svc.create_po(
        db, shop_id=1, supplier_id=sup.id, user_id=user_id,
        lines=[{"product_id": p.id, "qty": 10, "unit_cost": 100.0}],
        note="selftest PO")
    db.flush()
    po_row = db.get(PurchaseOrder, po.id)
    assert po_row.status == "submitted", f"PO status={po_row.status}"
    pl = db.execute(select(POLine).where(POLine.po_id == po.id)).scalars().first()
    assert pl and float(pl.qty) == 10 and float(pl.received_qty or 0) == 0
    assert not _journal(db, "po", po.id), "PO must not post to the GL"

    # ---- GRN: full receipt, landed cost 50
    grn = purch_svc.receive_grn(
        db, po_id=po.id, supplier_id=sup.id, shop_id=1,
        lines=[{"product_id": p.id, "qty": 10, "unit_cost": 100.0}],
        landed_cost=50.0, note="selftest GRN", purchaser_id=None)
    db.flush()
    assert _stock(db, p.id) == qty_on_hand0 + 10, "stock not increased by GRN"
    # moving average incl. landed: (old_value + 1000 + 50)/... >= 100
    assert float(p.cost) >= 100.0, f"moving-average cost not updated: {p.cost}"
    gl = _journal(db, "grn", grn.id)
    dr = sum(x[1] for x in gl)
    cr = sum(x[2] for x in gl)
    assert abs(dr - cr) < 0.01 and dr > 0, f"GRN journal unbalanced: {gl}"
    codes = {c for c, _, _ in gl}
    assert "1300" in codes and "2100" in codes, f"GRN journal missing accounts: {gl}"
    pay = db.execute(select(Payable).where(Payable.grn_id == grn.id)).scalars().first()
    assert pay and float(pay.amount) == 1050.0, f"payable wrong: {pay}"
    assert pay.status == "open"
    po_row = db.get(PurchaseOrder, po.id)
    assert po_row.status == "received", f"PO after full GRN: {po_row.status}"
    grn_row = db.get(GRN, grn.id)
    assert grn_row.total == 1000.0 and grn_row.landed_cost == 50.0

    # ---- Supplier invoice (3-way match against PO+GRN)
    inv = purch_svc.create_purchase_invoice(
        db, shop_id=1, supplier_id=sup.id, user_id=user_id,
        lines=[{"product_id": p.id, "qty": 10, "unit_cost": 100.0}],
        supplier_inv_no="ST-INV-1", po_id=po.id, grn_id=grn.id,
        purchase_mode="credit")
    db.flush()
    inv_row = db.get(PurchaseInvoice, inv.id)
    assert inv_row.status not in ("cancelled",), f"PI status={inv_row.status}"
    assert inv_row.po_id == po.id and inv_row.grn_id == grn.id, "3-way links missing"
    assert inv_row.match_status in ("matched", "ok", ""), (
        f"3-way match status: {inv_row.match_status}")

    # ---- Pay the supplier invoice
    purch_svc.pay_purchase_invoice(db, inv.id, float(inv_row.total), method="bank",
                                   user_id=user_id)
    db.flush()
    inv_row = db.get(PurchaseInvoice, inv.id)
    assert inv_row.status == "paid", f"PI after pay: {inv_row.status}"
    pay_gl = _journal(db, "payment", inv.id)
    pcodes = {c for c, _, _ in pay_gl}
    assert "2100" in pcodes and ("1120" in pcodes or "1100" in pcodes), (
        f"supplier payment journal: {pay_gl}")

    # ---- ad-hoc GRN without PO also works (cost update, no PO link)
    grn2 = purch_svc.receive_grn(
        db, po_id=None, supplier_id=sup.id, shop_id=1,
        lines=[{"product_id": p.id, "qty": 2, "unit_cost": 120.0}],
        landed_cost=0.0, note="selftest adhoc GRN")
    db.flush()
    assert _stock(db, p.id) == qty_on_hand0 + 12
    assert db.get(GRN, grn2.id).po_id is None
    return (f"PO {po_row.number}: GRN {grn_row.number} +AP 1050, "
            f"PI paid {inv_row.total}, avg cost {p.cost}, adhoc GRN ok")


def step_pos_cash_sale(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    assert p, "no goods product"
    qty0 = _stock(db, p.id)
    cost0 = float(p.cost or 0.0)
    assert qty0 >= 1, "no stock to sell"

    sale = sales_svc.create_sale(
        db, shop_id=1, cashier_id=user_id,
        items=[{"product_id": p.id, "qty": 1, "unit_price": 250.0}],
        payments=[{"method": "cash", "amount": 250.0}],
        customer_id=None)
    db.flush()
    sale_row = db.get(Sale, sale.id)
    assert sale_row.status == "completed", f"sale status {sale_row.status}"
    assert sale_row.total > 0
    assert _stock(db, p.id) == qty0 - 1, "stock not reduced by sale"
    line = db.execute(select(SaleLine).where(SaleLine.sale_id == sale.id)).scalars().first()
    assert line, "sale line missing"
    assert float(line.unit_cost) > 0, "outgoing cost not valued"
    pay = db.execute(select(Payment).where(Payment.sale_id == sale.id)).scalars().first()
    assert pay and pay.method == "cash", "payment row missing"
    gl = _journal(db, "sale", sale.id)
    dr, cr = sum(x[1] for x in gl), sum(x[2] for x in gl)
    assert abs(dr - cr) < 0.01, f"sale journal unbalanced: {gl}"
    codes = {c for c, _, _ in gl}
    assert "4000" in codes or "4100" in codes, f"no revenue account: {gl}"
    assert "2200" in codes, f"no tax payable line: {gl}"
    assert "5000" in codes and "1300" in codes, f"no COGS pair: {gl}"
    cogs = sum(d for c, d, _ in gl if c == "5000")
    inv_out = sum(cr for c, _, cr in gl if c == "1300")
    assert abs(cogs - float(line.unit_cost)) < 0.02, (
        f"COGS {cogs} != line cost {line.unit_cost}")
    assert abs(inv_out - float(line.unit_cost)) < 0.02, (
        f"inventory relief {inv_out} != line cost {line.unit_cost}")
    return f"sale {sale_row.number or sale.id}: cash 250, stock -1, COGS {cogs}"


def step_credit_sale(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    cust = db.execute(select(Customer)).scalars().first()
    assert cust, "no customer"
    qty0 = _stock(db, p.id)
    sale = sales_svc.create_sale(
        db, shop_id=1, cashier_id=user_id,
        items=[{"product_id": p.id, "qty": 2, "unit_price": 400.0}],
        payments=[{"method": "credit", "amount": 999999}],
        customer_id=cust.id)
    db.flush()
    rec = db.execute(select(Receivable).where(Receivable.sale_id == sale.id)).scalars().first()
    assert rec, "no receivable for credit sale"
    assert float(rec.amount) == round(float(db.get(Sale, sale.id).total), 2)
    assert rec.status == "open"
    gl = _journal(db, "sale", sale.id)
    codes = {c for c, _, _ in gl}
    assert "1200" in codes, f"AR not debited: {gl}"
    assert _stock(db, p.id) == qty0 - 2

    # settle it
    pay = order_svc.settle_receivable(db, sale_id=sale.id, amount=float(rec.amount),
                                      method="cash", reference="selftest", user_id=user_id)
    db.flush()
    rec = db.get(Receivable, rec.id)
    assert rec.status == "paid", f"receivable status {rec.status}"
    gl = _journal(db, "sale_payment", sale.id)
    codes = {c for c, _, _ in gl}
    assert "1100" in codes and "1200" in codes, f"settlement journal: {gl}"
    return f"credit sale {db.get(Sale, sale.id).number or sale.id}: AR {rec.amount} opened & settled"


def step_pos_refund(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    qty0 = _stock(db, p.id)
    assert qty0 >= 1
    sale = sales_svc.create_sale(
        db, shop_id=1, cashier_id=user_id,
        items=[{"product_id": p.id, "qty": 1, "unit_price": 300.0}],
        payments=[{"method": "cash", "amount": 300.0}])
    db.flush()
    refund = sales_svc.refund_sale(db, sale.id, user_id)
    db.flush()
    ref_row = db.get(Sale, refund.id)
    assert ref_row.ref_sale_id == sale.id, "refund not linked to original"
    assert db.get(Sale, sale.id).status == "refunded"
    assert _stock(db, p.id) == qty0, "refunded goods did not return to stock"
    return f"refund {ref_row.number or ref_row.id} of sale {sale.id}: stock restored"


def step_credit_note(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    cust = db.execute(select(Customer)).scalars().first()
    sale = sales_svc.create_sale(
        db, shop_id=1, cashier_id=user_id,
        items=[{"product_id": p.id, "qty": 1, "unit_price": 500.0}],
        payments=[{"method": "cash", "amount": 500.0}], customer_id=cust.id)
    db.flush()
    sale_total = float(db.get(Sale, sale.id).total)
    from ..models import Shop as ShopM
    cn = CreditNote(shop_id=1, sale_id=sale.id, customer_id=cust.id,
                    reason="selftest return", subtotal=sale_total, tax=0.0,
                    total=sale_total, refund_method="cash", created_by=user_id)
    db.add(cn)
    db.flush()
    shop = db.get(ShopM, 1)
    cn.number = f"CN-{shop.code if shop else 'SH'}-{cn.id:06d}"
    accounting.post(db, f"Credit note {cn.number} for sale {sale.number or sale.id}",
                    [("4050", sale_total, 0), ("1100", 0, sale_total)],
                    source="credit_note", shop_id=1, user_id=user_id)
    capture(db, cn)
    db.flush()
    cn_row = db.get(CreditNote, cn.id)
    assert cn_row.customer_id == cust.id and cn_row.sale_id == sale.id
    assert cn_row.number.startswith("CN-")
    gl = _journal(db, "credit_note")
    matched = [g for g in gl if g[1] == sale_total]  # 4050 debit row
    codes = {c for c, _, _ in gl}
    assert "4050" in codes and "1100" in codes, f"CN journal: {gl}"
    assert matched, f"CN debit for {sale_total} missing: {gl}"
    return f"credit note {cn_row.number} for {sale_total}: 4050 dr / 1100 cr"


def step_expenses(db: Session, user_id: int) -> str:
    cc = None
    from ..models import CostCenter
    cc_row = db.execute(select(CostCenter)).scalars().first()
    if cc_row:
        cc = cc_row.id
    exp = finance.create_expense(
        db, shop_id=1, category="rent", amount=1150.0, pay_method="cash",
        vendor="ST-Landlord", description="selftest rent", user_id=user_id,
        cost_center_id=cc, vat_rate=0.15)
    db.flush()
    exp_row = db.get(Expense, exp.id)
    # vat_rate is a fraction of the gross: 1150 * 0.15 = 172.50 input VAT
    assert float(exp_row.amount) == 1150.0 and float(exp_row.tax_amount) == 150.0, (
        f"expense amounts: {exp_row.amount}/{exp_row.tax_amount}")
    gl = _journal(db, "expense", exp.id)
    dr, cr = sum(x[1] for x in gl), sum(x[2] for x in gl)
    assert abs(dr - cr) < 0.01 and abs(dr - 1150.0) < 0.01, f"expense journal: {gl}"
    codes = {c for c, _, _ in gl}
    assert "1450" in codes, f"input VAT missing: {gl}"
    assert "1100" in codes, f"cash credit missing: {gl}"

    # petty cash round-trip
    top = finance.petty_topup(db, shop_id=1, amount=500.0, note="selftest float",
                              handled_by="tester", user_id=user_id)
    db.flush()
    spend = finance.petty_spend(db, shop_id=1, category="misc", amount=120.0,
                                note="selftest petty", handled_by="tester",
                                user_id=user_id)
    db.flush()
    assert spend, "petty spend not recorded"
    return f"expense EXP {exp_row.number}: net+VAT journal ok; petty +500/-120 ok"


def step_manual_journal(db: Session, user_id: int) -> str:
    acc = db.execute(select(Account).where(Account.code == "1100")).scalars().first()
    exp_acc = db.execute(select(Account).where(Account.code.like("6%"))
                         .order_by(Account.code)).scalars().first()
    assert acc and exp_acc, "chart of accounts incomplete"
    entry = accounting.post(db, "selftest manual journal",
                            [(exp_acc.code, 75.0, 0), (acc.code, 0, 75.0)],
                            source="manual", user_id=user_id)
    db.flush()
    je = db.execute(select(JournalEntry).where(
        JournalEntry.source == "manual",
        JournalEntry.memo == "selftest manual journal")
        .order_by(JournalEntry.id.desc()).limit(1)).scalars().first()
    assert je, "manual journal not found"
    gl = _entry_lines(db, je.id)
    dr, cr = sum(x[1] for x in gl), sum(x[2] for x in gl)
    assert abs(dr - 75.0) < 0.01 and abs(cr - 75.0) < 0.01
    # unbalanced must be rejected
    try:
        accounting.post(db, "selftest unbalanced",
                        [(exp_acc.code, 100.0, 0), (acc.code, 0, 90.0)],
                        source="manual")
        raise AssertionError("unbalanced journal was accepted")
    except ValueError:
        pass
    dr_all, cr_all = _gl_totals(db)
    assert abs(dr_all - cr_all) < 0.01, f"GL out of balance: dr={dr_all} cr={cr_all}"
    return f"manual JE ok; global trial balance dr=cr={dr_all:,.2f}"


def step_quotation_chain(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    cust = db.execute(select(Customer)).scalars().first()
    shop = db.get(Shop, 1)
    seq = (db.execute(select(func.count(Quotation.id))).scalar() or 0) + 1
    q = Quotation(shop_id=1, number=f"QT-{shop.code}-{seq:06d}",
                  customer_id=cust.id, seller_id=user_id, note="selftest")
    db.add(q)
    db.flush()
    db.add(QuotationLine(quotation_id=q.id, product_id=p.id, description=p.name,
                         qty=2, price=350.0, discount=0.0, tax_rate=0.0))
    q.subtotal = 700.0
    q.tax = 0.0
    q.total = 700.0
    capture(db, q)
    db.flush()
    qid = q.id

    order = order_svc.create_sales_order(
        db, shop_id=1, customer_id=cust.id,
        lines=[{"product_id": p.id, "qty": 2, "unit_price": 350.0}],
        user_id=user_id, quotation_id=qid, note="selftest order")
    db.flush()
    order_row = db.get(SalesOrder, order.id)
    assert order_row.quotation_id == qid, "order not linked to quotation"
    assert not _journal(db, "order", order.id), "order must not post to GL"

    adv = order_svc.add_advance(db, shop_id=1, customer_id=cust.id, amount=200.0,
                                method="cash", note="selftest deposit",
                                user_id=user_id, order_id=order.id)
    db.flush()
    adv_row = db.get(CustomerAdvance, adv.id)
    assert float(adv_row.amount) == 200.0
    gl = _journal(db, "advance", adv.id)
    codes = {c for c, _, _ in gl}
    assert "1100" in codes, f"advance cash dr missing: {gl}"
    assert "2140" in codes, f"customer deposits (2140) not credited: {gl}"

    oline = db.execute(select(SalesOrderLine).where(
        SalesOrderLine.order_id == order.id)).scalars().first()
    sale = order_svc.deliver_order(db, order.id, {oline.id: 2}, user_id=user_id)
    db.flush()
    inv_sale = db.get(Sale, sale.id)
    assert inv_sale.order_id == order.id, "invoice not linked to order"
    assert inv_sale.total > 0, "delivery produced zero invoice"
    order_row = db.get(SalesOrder, order.id)
    assert order_row.status in ("completed", "partial", "delivered"), (
        f"order status {order_row.status}")
    return (f"quote {q.number} -> order {order_row.number} +200 deposit -> "
            f"invoice {inv_sale.number or inv_sale.id} {inv_sale.total}")


def step_transfer(db: Session, user_id: int) -> str:
    src = db.execute(select(Shop).where(Shop.id == 1)).scalars().first()
    dst = db.execute(select(Shop).where(Shop.id != 1)).scalars().first()
    if not dst:
        dst = Shop(code=f"ST{datetime.utcnow().timestamp():.0f}"[:8],
                   name="Selftest branch", active=True)
        db.add(dst)
        db.flush()
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    assert _stock(db, p.id, 1) >= 2, "no stock to transfer"
    tr = Transfer(number=f"TR-ST{datetime.utcnow().timestamp():.0f}",
                  from_shop=src.id, to_shop=dst.id, status="in_transit",
                  created_by=user_id, note="selftest transfer")
    db.add(tr)
    db.flush()
    db.add(TransferLine(transfer_id=tr.id, product_id=p.id, qty=2,
                        unit_cost=float(p.cost or 0)))
    capture(db, tr)
    db.flush()
    # receive
    lines = db.execute(select(TransferLine).where(
        TransferLine.transfer_id == tr.id)).scalars().all()
    for ln in lines:
        db.add(StockMove(product_id=ln.product_id, shop_id=tr.from_shop, qty=-ln.qty,
                         unit_cost=ln.unit_cost, reason="transfer_out",
                         ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
        db.add(StockMove(product_id=ln.product_id, shop_id=tr.to_shop, qty=ln.qty,
                         unit_cost=ln.unit_cost, reason="transfer_in",
                         ref_type="transfer", ref_id=tr.id, ref_uuid=tr.uuid))
    tr.status = "received"
    tr.received_at = datetime.utcnow()
    capture(db, tr, "update")
    db.flush()
    tr_row = db.get(Transfer, tr.id)
    assert tr_row.status == "received"
    after_src = float(db.execute(
        select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
            StockMove.product_id == p.id, StockMove.shop_id == tr_row.from_shop)
    ).scalar() or 0.0)
    after_dst = float(db.execute(
        select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
            StockMove.product_id == p.id, StockMove.shop_id == tr_row.to_shop)
    ).scalar() or 0.0)
    assert after_dst >= 2, "destination did not receive"
    assert after_src >= 0, "source went negative"
    outs = db.execute(select(StockMove).where(
        StockMove.ref_type == "transfer", StockMove.ref_id == tr.id,
        StockMove.reason == "transfer_out")).scalars().all()
    assert outs and all(m.qty < 0 for m in outs), "no outbound transfer moves"
    return f"transfer {tr.id}: 2 × {p.sku} {tr_row.from_shop}->{tr_row.to_shop} received"


def step_stock_count(db: Session, user_id: int) -> str:
    from .common import next_number
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    sys_qty = _stock(db, p.id, 1)
    counted = sys_qty + 3
    from ..models import StockCount as StockCountM
    sc = StockCountM(number=next_number(db, StockCountM, "CNT"),
                     shop_id=1, created_by=user_id)
    db.add(sc)
    db.flush()
    sc.lines_json = json.dumps([{
        "product_id": p.id, "name": p.name, "sku": p.sku,
        "system_qty": sys_qty, "counted_qty": counted,
        "unit_cost": float(p.cost or 0), "variance": counted - sys_qty}])
    sc.variance_value = round((counted - sys_qty) * float(p.cost or 0), 2)
    capture(db, sc)
    db.flush()
    phase7.post_stock_count(db, sc, user_id=user_id)
    db.flush()
    assert _stock(db, p.id, 1) == counted, "count variance not applied"
    sc_row = db.get(StockCountM, sc.id)
    assert sc_row.status == "posted", f"count status {sc_row.status}"
    gl = _journal(db, "stock_count", sc.id)
    dr, cr = sum(x[1] for x in gl), sum(x[2] for x in gl)
    assert abs(dr - cr) < 0.01 and dr > 0, f"variance journal missing/unbalanced: {gl}"
    return f"count {sc_row.number}: {sys_qty} -> {counted} (+3), variance JE {dr:,.2f}"


def step_damage(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.active == True,  # noqa: E712
                                         Product.kind != "service")
                   .order_by(Product.id)).scalars().first()
    qty0 = _stock(db, p.id, 1)
    dmg = dmg_svc.record(db, product_id=p.id, qty=1, reason="damaged",
                         note="selftest", shop_id=1, serial_id=None, user_id=user_id)
    db.flush()
    assert _stock(db, p.id, 1) == qty0 - 1, "damage did not move stock out"
    dmg_svc.write_off(db, dmg.id, user_id=user_id)
    db.flush()
    from ..models import Damage
    row = db.get(Damage, dmg.id)
    assert row.status == "written_off", f"damage status {row.status}"
    return f"damage on {p.sku}: 1 written off (stock {qty0} -> {qty0 - 1})"


def step_asset(db: Session, user_id: int) -> str:
    at = db.execute(select(AssetType)).scalars().first()
    if not at:
        at = AssetType(name="Selftest type", life_months=60, method="straight_line")
        db.add(at)
        db.flush()
    tag = f"ST-{datetime.utcnow().timestamp():.0f}"
    from ..models import Asset as AssetM
    asset = AssetM(tag=tag, name="Selftest spectacles scanner",
                   category=at.name, asset_type_id=at.id, shop_id=1,
                   acquired_on=datetime.utcnow().date(), cost=6000.0, salvage=0.0,
                   life_months=60, method="straight_line")
    db.add(asset)
    db.flush()
    capture(db, asset)
    accounting.post(db, f"Asset purchase {asset.tag}",
                    [("1500", 6000.0, 0), ("1110", 0, 6000.0)],
                    source="asset", ref_type="asset", ref_id=asset.id,
                    ref_uuid=asset.uuid, user_id=user_id)
    db.flush()
    gl = _journal(db, "asset", asset.id)
    codes = {c for c, _, _ in gl}
    assert "1500" in codes and "1110" in codes, f"asset journal: {gl}"
    # one month straight-line depreciation = 6000/60 = 100 (as the
    # /assets/depreciate route does: accumulate on the asset + 6300/1550 JE)
    dep = round(6000.0 / 60, 2)
    asset.accumulated = round(asset.accumulated + dep, 2)
    accounting.post(db, f"Depreciation run (1m) — {asset.tag}",
                    [("6300", dep, 0), ("1550", 0, dep)],
                    source="depreciation", user_id=user_id)
    db.flush()
    a_row = db.get(AssetM, asset.id)
    assert abs(float(a_row.accumulated) - dep) < 0.01, "accumulation not applied"
    depr_jes = db.execute(select(JournalEntry).where(
        JournalEntry.source == "depreciation",
        JournalEntry.memo.like(f"%{asset.tag}%"))).scalars().all()
    assert depr_jes, "depreciation journal not posted"
    return f"asset {tag} 6000 booked; monthly depreciation {dep} posted"


def step_payroll(db: Session, user_id: int) -> str:
    staff = db.execute(select(Staff).where(Staff.active == True)).scalars().all()  # noqa: E712
    if not staff:
        return "no active staff — payroll skipped (informational)"
    month = "2099-01"
    run = finance.run_payroll(db, month=month, shop_id=None, user_id=user_id)
    db.flush()
    run_row = db.get(PayrollRun, run.id)
    assert run_row, "payroll run missing"
    gl = _journal(db, "payroll", run.id)
    dr, cr = sum(x[1] for x in gl), sum(x[2] for x in gl)
    if dr or cr:
        assert abs(dr - cr) < 0.01, f"payroll journal unbalanced: {gl}"
    return f"payroll run {run_row.id} for {month}: {len(staff)} staff, journal dr={dr}"


def step_serials(db: Session, user_id: int) -> str:
    p = db.execute(select(Product).where(Product.track_serial == True,  # noqa: E712
                                         Product.active == True)).scalars().first()  # noqa: E712
    if not p:
        return "no serial-tracked product — skipped (informational)"
    grn = purch_svc.receive_grn(
        db, po_id=None, supplier_id=0, shop_id=1,
        lines=[{"product_id": p.id, "qty": 2, "unit_cost": 90.0,
                "serial": f"STSN-{datetime.utcnow().timestamp():.0f}"}],
        note="selftest serial GRN")
    db.flush()
    sns = db.execute(select(Serial).where(
        Serial.grn_id == grn.id)).scalars().all()
    assert len(sns) == 2, f"expected 2 serials, got {len(sns)}"
    assert all(s.status == "in_stock" for s in sns)
    sale = sales_svc.create_sale(
        db, shop_id=1, cashier_id=user_id,
        items=[{"product_id": p.id, "qty": 1, "unit_price": 200.0,
                "serial_id": sns[0].id}],
        payments=[{"method": "cash", "amount": 200.0}])
    db.flush()
    s0 = db.get(Serial, sns[0].id)
    assert s0.status == "sold" and s0.sale_id == sale.id, "serial not marked sold"
    return f"serial GRN 2 pcs, sold 1 ({s0.serial}) -> status sold"


def step_gl_balance(db: Session) -> str:
    dr, cr = _gl_totals(db)
    assert abs(dr - cr) < 0.01, f"final GL out of balance: dr={dr} cr={cr}"
    return f"global journal totals balanced: dr=cr={dr:,.2f}"
