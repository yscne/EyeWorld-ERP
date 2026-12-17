"""Every shop is a branch or a franchise and buys its stock from head office at
cost plus its own rate: goods bought for 1,00,000 reach a 10 % shop at 1,10,000."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from test_counter_workflows import _admin, _order, _post_order, _stocked_product
from test_head_office import _head_office, _requests, _shop_user
from test_ho_supply_flow import _arrive, _buy, _checked_stock, _db, _ho_id, _last

from optiflow.models import (Account, JournalEntry, JournalLine, MaterialReturn, ParcelProblem, Product, Shop, StockMove,
                             StockRequest, Transfer, TransferLine)
from optiflow.services import accounting, quality, shop_supply
from optiflow.services import stock_requests as req_svc

CODES = (shop_supply.DUE_FROM_SHOPS, shop_supply.DUE_TO_HO, shop_supply.HO_MARGIN, shop_supply.SHOP_RATE)


def _terms(shop_id: int, kind: str, rate) -> None:
    with _db() as db:
        s = db.get(Shop, shop_id)
        s.is_franchise, s.supply_rate = kind == "franchise", float(rate)
        db.commit()


@pytest.fixture(autouse=True)
def _rates():
    _terms(2, "branch", 10)
    _terms(3, "franchise", 25)
    yield
    _terms(2, "branch", 0)
    _terms(3, "branch", 0)


def _books(shop_id: int, tr_id: int | None = None) -> dict[str, float]:
    """Debits less credits per account in a shop's books."""
    with _db() as db:
        stmt = (select(Account.code, func.sum(JournalLine.debit - JournalLine.credit))
                .join(JournalLine, JournalLine.account_id == Account.id)
                .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
                .where(JournalLine.shop_id == shop_id).group_by(Account.code))
        if tr_id:
            stmt = stmt.where(JournalEntry.ref_type == "transfer", JournalEntry.ref_id == tr_id)
        return {c: round(v, 2) for c, v in db.execute(stmt).all() if abs(v) > 0.004}


def _lines(tr_id: int) -> list[tuple]:
    with _db() as db:
        return [(x.qty, x.unit_cost, x.unit_price) for x in db.execute(
            select(TransferLine).where(TransferLine.transfer_id == tr_id).order_by(TransferLine.id)).scalars()]


def _move(ho, pid: int, to: int, qty: float) -> Transfer:
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": str(_ho_id()), "to_shop": str(to), "lines": json.dumps([{"product_id": pid, "qty": qty}])})
    assert r.status_code == 303, r.text
    return _last(Transfer)


# ----------------------------------------------------------------- the shop form
def test_head_office_adds_and_edits_a_shop_with_its_type_and_rate():
    ho = _head_office()
    r = ho.post("/shops", data={"name": "Rate Town", "code": "rt1", "kind": "franchise", "supply_rate": "12.5"},
                follow_redirects=False)
    assert r.status_code == 303, r.text
    with _db() as db:
        s = db.execute(select(Shop).where(Shop.name == "Rate Town")).scalar_one()
        assert (s.code, s.is_franchise, s.supply_rate) == ("RT1", True, 12.5)
        sid, token = s.id, s.token
    assert "12.5 %" in ho.get("/shops").text and token[:12] not in ho.get("/shops").text
    assert token[:12] in _admin().get("/shops").text
    page = ho.get(f"/shops/{sid}/edit").text
    assert '<option value="franchise" selected>' in page and 'value="12.5"' in page
    form = {"name": "Rate Town", "kind": "branch", "supply_rate": "0", "order_prefix": "RTT"}
    assert ho.post(f"/shops/{sid}/edit", data=form, follow_redirects=False).status_code == 303
    with _db() as db:
        s = db.get(Shop, sid)
        assert (s.is_franchise, s.supply_rate, s.order_prefix) == (False, 0, "RTT")
    for bad in ({"kind": ""}, {"kind": "other"}, {"supply_rate": ""}, {"supply_rate": "ten"}, {"supply_rate": "-1"},
                {"supply_rate": "501"}, {"supply_rate": "nan"}):
        assert ho.post(f"/shops/{sid}/edit", data={**form, **bad}).status_code == 400, bad
        assert ho.post("/shops", data={"name": "Bad", "kind": "branch", "supply_rate": "1", **bad}).status_code == 400
    # a code in use is refused, not silently ignored
    assert ho.post("/shops", data={"name": "Twice", "code": "RT1", "kind": "branch", "supply_rate": "1"}).status_code == 409
    with _db() as db:
        db.get(Shop, sid).active = False
        db.commit()
    # head office itself has no type or rate, and can still be edited
    page = ho.get(f"/shops/{_ho_id()}/edit").text
    assert "supply_rate" not in page
    assert ho.post(f"/shops/{_ho_id()}/edit", data={"name": "Head Office"}, follow_redirects=False).status_code == 303


# ----------------------------------------------------- bought for a shop, sold to it
@pytest.mark.parametrize("shop_id, price", [(2, 110_000), (3, 125_000)])
def test_stock_bought_for_a_lakh_is_sold_to_the_shop_at_its_rate(shop_id, price):
    ho = _head_office()
    # older stock at another cost: the shop pays on what was paid for its goods
    pid = _stocked_product(f"RATE-LAKH{shop_id}", 1, 50)
    before_ho, before = _books(_ho_id()), _books(shop_id)
    po = _buy(ho, pid, 1000, 100, for_shop=str(shop_id))
    _arrive(ho, po.id)
    with _db() as db:
        req = db.execute(select(StockRequest).where(StockRequest.po_id == po.id)).scalar_one()
        quality.inward(db, req, passed=True, ticks=[k for k, _ in quality.inward_checks(db, req)], user_id=1)
        db.commit()
        rid = req.id
        assert db.get(Product, pid).cost < 100            # the average is lower
    assert f"cost + {10 if shop_id == 2 else 25} %" in ho.get("/head-office").text
    assert ho.post(f"/head-office/requests/{rid}/dispatch", follow_redirects=False).status_code == 303
    tr = _last(Transfer)
    assert _lines(tr.id) == [(1000, 100, price / 1000)]
    assert _books(shop_id, tr.id) == {}                   # not charged before it arrives
    with _shop_user(shop_id) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
        page = shop.get(f"/transfers/{tr.id}").text
        assert ("1,10,000.00" if shop_id == 2 else "1,25,000.00") in page
        # the shop sees its price, not what head office paid or makes
        assert "Cost each" not in page and "margin" not in page.lower().split('id="price"')[1].split("</div>\n<script>")[0]
    assert _books(_ho_id(), tr.id) == {"1240": price, "1300": -100_000, "4290": -(price - 100_000)}
    assert _books(shop_id, tr.id) == {"1300": 100_000, "5060": price - 100_000, "2160": -price}
    # across the company stock stays at what was paid, and nothing is earned by moving it
    after_ho, after = _books(_ho_id()), _books(shop_id)
    assert after["1300"] - before.get("1300", 0) == 100_000
    assert after_ho.get("1300", 0) == before_ho.get("1300", 0)
    with _db() as db:
        codes = {r["code"] for r in accounting.pnl(db)["rows"]}
        assert not codes & {"4290", "5060"}
        assert any(r["code"] == "5060" for r in accounting.pnl(db, shop_id=shop_id)["rows"])
        assert {m.unit_cost for m in db.execute(select(StockMove).where(
            StockMove.ref_type == "transfer", StockMove.ref_id == tr.id)).scalars()} == {100}
    page = ho.get(f"/transfers/{tr.id}").text
    assert "Cost each" in page and "margin" in page


def test_a_new_rate_changes_only_what_is_sent_after_it():
    ho = _head_office()
    pid = _checked_stock(ho, "RATE-LATER", 6)
    with _db() as db:
        cost = db.get(Product, pid).cost
    first = _move(ho, pid, 2, 2)
    _terms(2, "branch", 20)
    second = _move(ho, pid, 2, 2)
    assert [x[2] for x in _lines(first.id) + _lines(second.id)] == [round(cost * 1.1, 4), round(cost * 1.2, 4)]
    with _shop_user(2) as shop:
        for tr in (first, second):
            assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    assert _books(2, first.id)["2160"] == -round(2 * cost * 1.1, 2)
    assert "cost + 10 %" in ho.get(f"/transfers/{first.id}").text


def test_goods_one_shop_sends_another_are_not_sold():
    ho, pid = _head_office(), _stocked_product("RATE-SIDE", 1, 5)
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": "1", "to_shop": "2", "lines": json.dumps([{"product_id": pid, "qty": 2}])})
    assert r.status_code == 303
    tr = _last(Transfer)
    assert _lines(tr.id) == [(2, 40, None)] and 'id="price"' not in ho.get(f"/transfers/{tr.id}").text
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    assert _books(2, tr.id) == {}


# ------------------------------------------------------------- what is not paid for
def test_the_shop_pays_only_for_what_arrives_fine_and_again_for_what_is_found():
    ho = _head_office()
    pid = _checked_stock(ho, "RATE-LOST", 5)
    with _db() as db:
        cost = db.get(Product, pid).cost
    ho0, shop0 = _books(_ho_id()).get("5170", 0), _books(2).get("5170", 0)
    tr = _move(ho, pid, 2, 5)
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False, data={
            f"ok_{pid}": "3", "note": "two not in the box", "what": "missing"}).status_code == 303
    assert _books(2, tr.id)["2160"] == -round(3 * cost * 1.1, 2)
    assert _books(_ho_id(), tr.id)["1240"] == round(3 * cost * 1.1, 2)
    # the loss is head office's, which sent the parcel
    assert round(_books(2).get("5170", 0) - shop0, 2) == 0
    assert round(_books(_ho_id()).get("5170", 0) - ho0, 2) == round(2 * cost, 2)
    assert "2 credited" in ho.get(f"/transfers/{tr.id}").text
    pp = _last(ParcelProblem)
    assert ho.post(f"/head-office/problems/{pp.id}/found", follow_redirects=False).status_code == 303
    assert _books(2, tr.id)["2160"] == -round(5 * cost * 1.1, 2)
    assert round(_books(2).get("5170", 0) - shop0, 2) == 0 and round(_books(_ho_id()).get("5170", 0) - ho0, 2) == 0


def test_a_courier_claim_pays_whoever_bore_the_loss():
    ho = _head_office()
    pid = _checked_stock(ho, "RATE-CLAIM", 2)
    tr = _move(ho, pid, 2, 2)
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False, data={
            f"ok_{pid}": "1", "note": "crushed", "what": "damaged"}).status_code == 303
    pp = _last(ParcelProblem)
    ho0, shop0 = _books(_ho_id()).get("1120", 0), _books(2).get("1120", 0)
    assert ho.post(f"/head-office/problems/{pp.id}/claim", data={"amount": "30"}, follow_redirects=False).status_code == 303
    assert ho.post(f"/head-office/problems/{pp.id}/paid", data={"amount": "30", "method": "bank"},
                   follow_redirects=False).status_code == 303
    assert (_books(_ho_id()).get("1120", 0) - ho0, _books(2).get("1120", 0) - shop0) == (30, 0)


@pytest.mark.parametrize("outcome", ["shop", "supplier", "scrap"])
def test_goods_head_office_takes_back_are_credited_at_the_price_paid(outcome):
    from optiflow.services import returns
    ho = _head_office()
    pid = _stocked_product(f"RATE-RET-{outcome}", 1, 0)
    stock0 = _books(2).get("1300", 0)
    po = _buy(ho, pid, 4, 100, for_shop="2")
    _arrive(ho, po.id)
    with _db() as db:
        req = db.execute(select(StockRequest).where(StockRequest.po_id == po.id)).scalar_one()
        quality.inward(db, req, passed=True, ticks=[k for k, _ in quality.inward_checks(db, req)], user_id=1)
        tr = req_svc.dispatch(db, req, 1)
        db.flush()
        req_svc.receive(db, req, 1)
        db.flush()
        line = req_svc.lines_of(db, req.id)[0]
        ret = returns.create(db, shop_id=2, product_id=pid, qty=1, reason="scratched", note="", wants="credit",
                             request_line_id=line.id, user_id=1)
        returns.accept(db, ret, outcome=outcome, replace=False, reply="", user_id=1)
        db.commit()
        tid = tr.id
    assert _books(2, tid)["2160"] == -330 and _books(2, tid)["5060"] == 30
    assert _books(_ho_id(), tid)["1240"] == 330
    assert round(_books(2)["1300"] - stock0, 2) == 300    # three left on its shelf, at cost
    with _db() as db:
        assert shop_supply.totals_of(db, tid)["credited"] == 110
        assert _last(MaterialReturn).outcome == outcome


# -------------------------------------------------------------- the shop's own frame
def test_a_shops_own_frame_coming_back_from_the_lab_is_not_charged_again():
    with _db() as db:
        frame, lens = _stocked_product("RATE-OWN-F", 2, 1), _stocked_product("RATE-OWN-L", _ho_id(), 2, kind="lens")
        from optiflow.models import SalesOrder
        o = db.get(SalesOrder, _order(_post_order(_admin(), shop_id="2", lines=json.dumps(
            [{"product_id": frame, "qty": 1, "unit_price": 100}]))).id)
        there = Transfer(number="TRF-OWN-1", from_shop=2, to_shop=_ho_id(), order_id=o.id)
        db.add(there)
        db.flush()
        shop_supply.add_lines(db, there, [(frame, 1)])
        there.status = "received"
        back = Transfer(number="TRF-OWN-2", from_shop=_ho_id(), to_shop=2, order_id=o.id)
        db.add(back)
        db.flush()
        shop_supply.add_lines(db, back, [(frame, 1), (lens, 2)])
        db.commit()
        bid = back.id
        back.status = "cancelled"      # nothing is really on its way
        there.status = "cancelled"
        db.commit()
    assert _lines(bid) == [(1, 40, None), (2, 40, 44)]


def test_the_send_screens_show_the_price_to_head_office_only():
    ho = _head_office()
    _checked_stock(ho, "RATE-SCREEN", 1)
    page = ho.get("/transfers/new").text
    assert '"2": 10.0' in page and '"cost"' in page
    assert 'data-rate="10.0"' in ho.get("/head-office/buy").text
