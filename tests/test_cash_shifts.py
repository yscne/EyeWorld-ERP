"""An order may outlive several shifts. Cash must move in the correct shop's open drawer."""
import json

from sqlalchemy import func, select

from optiflow.models import (CreditNote, CustomerAdvance, JournalEntry, Payment, Receivable,
                             Sale, SalesOrder, SalesOrderLine, StockMove)
from optiflow.services import accounting, sales
from test_counter_workflows import _admin, _money, _paid_order, _rows_one, _till_open
from test_head_office import _shop_user
from test_remakes_and_cancellations import _in_progress
from test_visit_flow import _db, _login


def _blocked(client, path, **form):
    def counts():
        with _db() as db:
            return [db.scalar(select(func.count(model.id))) for model in
                    (JournalEntry, CustomerAdvance, Payment, Sale, StockMove, CreditNote)]
    before = counts()
    resp = client.post(path, data=form, follow_redirects=False)
    assert resp.status_code == 409 and "Open a shift" in resp.text, (path, resp.text[:200])
    assert counts() == before


def test_order_without_shift_then_open_from_order():
    cashier = _login("shift_cashier", "cashier")
    order, line = _paid_order(cashier, "9000097031")
    path = f"/orders/{order.id}"
    pid = _rows_one(select(SalesOrderLine.product_id).where(SalesOrderLine.id == line))
    form = dict(customer_id=order.customer_id, lines=json.dumps([
        dict(product_id=pid, qty=1, unit_price=100, tax_rate=0)]))
    assert cashier.post(path+"/edit", data=form, follow_redirects=False).status_code == 303
    assert "Open shift" in cashier.get(path).text
    with _till_open(2):
        _blocked(cashier, path+"/collect", amount=40, method="cash")
        _blocked(cashier, "/advances/add", order_id=order.id, amount=20)
        _blocked(cashier, "/advances", customer_id=order.customer_id, amount=30)
    assert _money(order.id)["paid"] == 0
    assert cashier.post(path+"/collect", data=dict(method="card", amount=10), follow_redirects=False).status_code == 303
    opening = dict(order_id=order.id, shop_id=1, float=50)
    r = cashier.post("/pos/shift/open", data=opening, follow_redirects=False)
    assert r.headers["location"] == path+"#payment"
    assert cashier.post("/pos/shift/open", data=opening).status_code == 409
    assert cashier.post(path+"/collect", data=dict(amount=40), follow_redirects=False).status_code == 303
    adv = _rows_one(select(CustomerAdvance.id).where(CustomerAdvance.order_id == order.id,
                                                     CustomerAdvance.method == "cash"))
    cashier.post("/pos/shift/close", data=dict(shop_id=1, counted=90))
    _blocked(cashier, f"/advances/{adv}/refund", method="cash")
    assert _money(order.id)["held"] == 50
    with _till_open(1):
        assert cashier.post(f"/advances/{adv}/refund", data={"method":"cash"}, follow_redirects=False).status_code == 303
    assert _money(order.id)["held"] == 10


def test_invoice_cash_and_mixed_refund_are_atomic():
    client = _admin()
    order, line = _paid_order(client, "9000097032")
    path = f"/orders/{order.id}"
    client.post(path+"/deliver", data={f"deliver_{line}":1})
    sale = _rows_one(select(Sale.id).where(Sale.order_id == order.id))
    rec = _rows_one(select(Receivable.id).where(Receivable.sale_id == sale))
    for endpoint in (path+"/collect", f"/payments/{sale}", f"/accounting/receivables/{rec}/pay"):
        _blocked(client, endpoint, amount=20, method="cash")
    assert _money(order.id)["due"] == 100
    assert client.post(f"/payments/{sale}", data=dict(amount=60, method="bank"), follow_redirects=False).status_code == 303
    with _till_open(1):
        assert client.post(path+"/collect", data=dict(amount=40), follow_redirects=False).status_code == 303
    _blocked(client, "/credit-notes", sale_id=sale, total=10, reason="wrong lens delivered", refund_method="cash")
    _blocked(client, f"/pos/refund/{sale}")
    assert _rows_one(select(Sale.status).where(Sale.id == sale)) != "refunded"
    with _till_open(1):
        assert client.post(f"/pos/refund/{sale}", follow_redirects=False).status_code == 303
        with _db() as db:
            assert sales.shift_cash(db, accounting.current_shift(db, 1)) == -40


def test_cancellation_cash_refund_is_in_branch_drawer():
    with _shop_user(1) as shop:
        order, _, _, ho = _in_progress(shop, "QA-CANCEL-CASH")
        shop.post(f"/orders/{order.id}/cancel", data={"reason":"customer changed plans"})
    url = f"/head-office/orders/{order.id}/cancel"
    form = dict(decision="approve", cut_lens_fee=300, method="cash")
    _blocked(ho, url, **form)
    assert _rows_one(select(SalesOrder.cancel_state).where(SalesOrder.id == order.id)) == "pending_ho"
    with _till_open(1):
        assert ho.post(url, data=form, follow_redirects=False).status_code == 303
        with _db() as db:
            assert sales.shift_cash(db, accounting.current_shift(db, 1)) == -700
