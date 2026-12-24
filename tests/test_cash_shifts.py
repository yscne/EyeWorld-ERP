"""Money on a sales order needs no till shift; the POS, its refunds and loose advances do."""
import json

import pytest
from sqlalchemy import func, select, update

from optiflow.models import (CreditNote, CustomerAdvance, JournalEntry, Payment, Receivable,
                             Sale, SalesOrder, SalesOrderLine, Shift, StockMove)
from optiflow.services import accounting, sales
from test_counter_workflows import _admin, _money, _paid_order, _rows_one, _stocked_product, _till_open
from test_head_office import _shop_user
from test_remakes_and_cancellations import _in_progress
from test_visit_flow import _db, _login


@pytest.fixture(autouse=True)
def _no_open_shift():
    """Other files may leave a till open."""
    with _db() as db:
        db.execute(update(Shift).where(Shift.status == "open").values(status="closed"))
        db.commit()


def _blocked(client, path, **form):
    def counts():
        with _db() as db:
            return [db.scalar(select(func.count(model.id))) for model in
                    (JournalEntry, CustomerAdvance, Payment, Sale, StockMove, CreditNote)]
    before = counts()
    resp = client.post(path, data=form, follow_redirects=False)
    assert resp.status_code == 409 and "Open a shift" in resp.text, (path, resp.text[:200])
    assert counts() == before


def _ok(client, path, **form):
    r = client.post(path, data=form, follow_redirects=False)
    assert r.status_code == 303, (path, r.text[:200])


def test_order_cash_needs_no_shift():
    cashier = _login("shift_cashier", "cashier")
    order, line = _paid_order(cashier, "9000097031")
    path = f"/orders/{order.id}"
    page = cashier.get(path).text
    assert "Open shift" not in page and '<option value="cash" selected>' in page
    pid = _rows_one(select(SalesOrderLine.product_id).where(SalesOrderLine.id == line))
    # on the order form itself, then later on the order's page
    _ok(cashier, path+"/edit", customer_id=order.customer_id, payments=json.dumps([dict(method="cash", amount=15)]),
        lines=json.dumps([dict(product_id=pid, qty=1, unit_price=100, tax_rate=0)]))
    _ok(cashier, path+"/collect", amount=25, method="cash")
    _ok(cashier, "/advances/add", order_id=order.id, amount=10)
    assert _money(order.id)["held"] == 50
    adv = _rows_one(select(func.max(CustomerAdvance.id)).where(CustomerAdvance.order_id == order.id))
    _ok(cashier, f"/advances/{adv}/refund", method="cash")
    assert _money(order.id)["held"] == 40
    # an advance that belongs to no order still goes through a shift
    _blocked(cashier, "/advances", customer_id=order.customer_id, amount=30)


def test_order_invoice_cash_needs_no_shift_but_refunds_do():
    client = _admin()
    order, line = _paid_order(client, "9000097032")
    path = f"/orders/{order.id}"
    client.post(path+"/deliver", data={f"deliver_{line}":1})
    sale = _rows_one(select(Sale.id).where(Sale.order_id == order.id))
    rec = _rows_one(select(Receivable.id).where(Receivable.sale_id == sale))
    _ok(client, f"/payments/{sale}", amount=20, method="cash")
    _ok(client, path+"/collect", amount=20, method="cash")
    _ok(client, f"/accounting/receivables/{rec}/pay", amount=60)
    assert _money(order.id)["due"] == 0
    _blocked(client, "/credit-notes", sale_id=sale, total=10, reason="wrong lens delivered", refund_method="cash")
    _blocked(client, f"/pos/refund/{sale}")
    assert _rows_one(select(Sale.status).where(Sale.id == sale)) != "refunded"


def test_the_till_still_needs_a_shift():
    client = _admin()
    pid = _stocked_product("SHIFT-POS", 1, 2)
    r = client.post("/pos/checkout", follow_redirects=False, data={"cart": json.dumps({"shop_id": 1,
        "items": [{"product_id": pid, "qty": 1, "unit_price": 100}], "payments": [{"method": "cash", "amount": 100}]})})
    assert r.status_code == 409 and "No shift is open" in r.text


def test_cancellation_cash_refund_with_and_without_a_shift():
    for till in (False, True):
        with _shop_user(1) as shop:
            order, _, _, ho = _in_progress(shop, f"QA-CANCEL-CASH-{till}")
            shop.post(f"/orders/{order.id}/cancel", data={"reason":"customer changed plans"})
        url, form = f"/head-office/orders/{order.id}/cancel", dict(decision="approve", cut_lens_fee=300, method="cash")
        if not till:
            _ok(ho, url, **form)
        else:
            with _till_open(1):
                _ok(ho, url, **form)
                with _db() as db:       # counted in the shift that was open
                    assert sales.shift_cash(db, accounting.current_shift(db, 1)) == -700
        assert _rows_one(select(SalesOrder.cancel_state).where(SalesOrder.id == order.id)) == "approved"
