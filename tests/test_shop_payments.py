"""Shops pay head office for the stock it sold them: recorded once, in both
sets of books, and cancelled with a reason when wrong."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import uuid4

from test_counter_workflows import _admin
from test_head_office import _head_office, _shop_user
from test_ho_supply_flow import _checked_stock, _db, _ho_id, _last, _ledger_balanced
from test_shop_rates import _books, _move, _rates  # noqa: F401  (shop 2 at 10 %, shop 3 at 25 %)

from optiflow.models import FinancialYear, Product, ShopPayment
from optiflow.services import accounting, shop_supply

URL = "/head-office/shop-accounts/2"


def _bal(shop_id: int = 2) -> dict:
    with _db() as db:
        return shop_supply.balances(db).get(shop_id, {"charged": 0.0, "paid": 0.0, "owed": 0.0})


def _pay(client, amount, shop_id: int = 2, **more):
    return client.post(f"/head-office/shop-accounts/{shop_id}/pay", follow_redirects=False,
                       data={"amount": str(amount), "method": "bank", "paid_on": f"{date.today():%Y-%m-%d}", **more})


def _count() -> int:
    with _db() as db:
        return db.query(ShopPayment).count()


def test_a_shop_is_charged_pays_part_and_owes_the_rest():
    ho = _head_office()
    before = _bal()
    pid = _checked_stock(ho, "PAY-STOCK", 10)
    with _db() as db:
        cost = db.get(Product, pid).cost
    tr = _move(ho, pid, 2, 10)
    assert _bal() == before                              # nothing owed before it arrives
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    price = round(10 * cost * 1.1, 2)
    assert round(_bal()["owed"] - before["owed"], 2) == price
    ho0, shop0 = _books(_ho_id()), _books(2)
    r = _pay(ho, "200.50", ref="UTR 991", note="first part")
    assert r.status_code == 303, r.text
    p = _last(ShopPayment)
    assert r.headers["location"] == f"{URL}?paid={p.id}" and p.number.startswith("SP-")
    after = _bal()
    assert round(after["paid"] - before["paid"], 2) == 200.50
    assert round(after["owed"] - before["owed"], 2) == round(price - 200.50, 2)
    # head office's bank and what it is due; the shop's bank and what it owes
    ho1, shop1 = _books(_ho_id()), _books(2)
    diff = lambda a, b, c: round(b.get(c, 0) - a.get(c, 0), 2)  # noqa: E731
    assert (diff(ho0, ho1, "1120"), diff(ho0, ho1, "1240")) == (200.50, -200.50)
    assert (diff(shop0, shop1, "1120"), diff(shop0, shop1, "2160")) == (-200.50, 200.50)
    assert _ledger_balanced("shop_payment", p.id)
    page = ho.get(f"{URL}?paid={p.id}").text
    assert p.number in page and "UTR 991" in page and "₹200.50" in page and tr.number in page
    with _db() as db:
        top = shop_supply.statement(db, 2)["rows"][0]
        assert top["change"] == -200.50 and top["balance"] == after["owed"]
    assert "Shop Accounts" in ho.get("/head-office/shop-accounts").text


def test_cash_paid_into_the_bank_leaves_the_shops_cash():
    ho = _head_office()
    ho0, shop0 = _books(_ho_id()), _books(2)
    assert _pay(ho, 70, method="deposit").status_code == 303
    ho1, shop1 = _books(_ho_id()), _books(2)
    assert round(ho1["1120"] - ho0.get("1120", 0), 2) == 70
    assert round(shop1["1100"] - shop0.get("1100", 0), 2) == -70


def test_the_same_form_sent_twice_is_one_payment():
    ho, form_id, n = _head_office(), uuid4().hex, _count()
    a, b = _pay(ho, 40, form_id=form_id), _pay(ho, 40, form_id=form_id)
    assert a.headers["location"] == b.headers["location"] and _count() == n + 1


def test_a_wrong_payment_is_cancelled_with_a_reason_and_stays_on_record():
    ho, before = _head_office(), _bal()
    assert _pay(ho, 90, method="cheque").status_code == 303
    p = _last(ShopPayment)
    url = f"{URL}/payments/{p.id}/cancel"
    assert ho.post(url, data={"why": " "}).status_code == 409
    assert ho.post(url.replace("/2/", "/3/"), data={"why": "x"}).status_code == 404     # another shop's
    assert ho.post(url, data={"why": "cheque bounced"}, follow_redirects=False).status_code == 303
    assert _bal() == before and _ledger_balanced("shop_payment", p.id)
    assert ho.post(url, data={"why": "again"}).status_code == 409 and _bal() == before
    assert "cheque bounced" in ho.get(URL).text


def test_what_cannot_be_a_payment_is_refused():
    ho, n = _head_office(), _count()
    tomorrow = f"{date.today() + timedelta(days=1):%d/%m/%Y}"
    for amount, more in ((0, {}), (-5, {}), ("", {}), ("abc", {}), ("nan", {}), ("inf", {}), (5, {"method": "iou"}),
                         (5, {"paid_on": tomorrow}), (5, {"paid_on": "soon"})):
        assert _pay(ho, amount, **more).status_code == 409, (amount, more)
    assert _pay(ho, 5, shop_id=_ho_id()).status_code == 404 and _pay(ho, 5, shop_id=9999).status_code == 404
    # a closed year's books stay closed
    with _db() as db:
        fy = FinancialYear(name="2001-02", start=datetime(2001, 4, 1), end=datetime(2002, 3, 31, 23, 59), status="closed")
        db.add(fy)
        db.commit()
    assert _pay(ho, 5, paid_on="01/05/2001").status_code == 409
    assert _count() == n
    with _db() as db:
        db.delete(db.get(FinancialYear, fy.id))
        db.commit()


def test_an_earlier_date_is_kept_and_paying_ahead_shows():
    ho = _head_office()
    day = date.today() - timedelta(days=3)
    owed = max(_bal(3)["owed"], 0)
    assert _pay(ho, owed + 25, shop_id=3, paid_on=f"{day:%d/%m/%Y}").status_code == 303
    assert _last(ShopPayment).paid_at.date() == day
    assert "Paid ahead" in ho.get("/head-office/shop-accounts/3").text
    assert "paid ahead" in ho.get("/head-office/shop-accounts").text


def test_only_head_office_and_the_administrator_open_shop_accounts():
    assert _admin().get(URL).status_code == 200
    n = _count()
    with _shop_user(2) as shop:
        assert shop.get("/head-office/shop-accounts").status_code == 403
        assert shop.get(URL).status_code == 403 and _pay(shop, 10).status_code == 403
    assert _count() == n


def test_paying_head_office_is_not_a_cost_or_income():
    ho = _head_office()
    with _db() as db:
        before = [accounting.pnl(db, shop_id=s)["net_profit"] for s in (None, 2, _ho_id())]
    assert _pay(ho, 60).status_code == 303
    with _db() as db:
        assert [accounting.pnl(db, shop_id=s)["net_profit"] for s in (None, 2, _ho_id())] == before
