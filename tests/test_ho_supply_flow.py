"""Head office end to end: buying for its own stock or for a shop, the check
before anything is given out, stock moves with tracking codes, the shop's
receiving check, and franchises (billed, followed by link, paid)."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from test_counter_workflows import _stocked_product
from test_head_office import _head_office, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.main import app
from optiflow.models import (Damage, Franchise, FranchiseSupply, JournalEntry, JournalLine, MaterialReturn, POLine,
                             PurchaseOrder, Shipment, StockCheck, StockRequest, Supplier, Transfer)
from optiflow.services import stock_requests as req_svc
from optiflow.services import supply
from optiflow.services.common import stock_on_hand


def _db():
    return get_sessionmaker("main")()


def _ho_id() -> int:
    with _db() as db:
        return req_svc.head_office_shop(db).id


def _sup() -> int:
    with _db() as db:
        return db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id


def _last(model):
    with _db() as db:
        return db.execute(select(model).order_by(model.id.desc())).scalars().first()


def _buy(ho, pid: int, qty: float, cost: float = 50, for_shop: str = "") -> PurchaseOrder:
    r = ho.post("/head-office/buy", follow_redirects=False, data={
        "supplier_id": str(_sup()), "for_shop": for_shop, "expected": "20/12/2026", "tracking": "SUP-77",
        "lines": json.dumps([{"product_id": pid, "qty": qty, "unit_cost": cost}])})
    assert r.status_code == 303, r.text
    return _last(PurchaseOrder)


def _arrive(ho, po_id: int) -> None:
    assert ho.post(f"/head-office/po/{po_id}/receive", follow_redirects=False).status_code == 303


def _check_of(pid: int) -> StockCheck:
    with _db() as db:
        return db.execute(select(StockCheck).where(StockCheck.product_id == pid)
                          .order_by(StockCheck.id.desc())).scalars().first()


def _free_at_ho(pid: int) -> float:
    with _db() as db:
        return req_svc.available_map(db, _ho_id()).get(pid, 0.0)


def _checked_stock(ho, sku: str, qty: float) -> int:
    pid = _stocked_product(sku, 2, 0)
    _arrive(ho, _buy(ho, pid, qty).id)
    assert ho.post(f"/head-office/checks/{_check_of(pid).id}", data={"result": "pass"},
                   follow_redirects=False).status_code == 303
    return pid


def _ledger_balanced(ref_type: str, ref_id: int) -> bool:
    with _db() as db:
        rows = db.execute(select(func.sum(JournalLine.debit), func.sum(JournalLine.credit))
                          .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
                          .where(JournalEntry.ref_type == ref_type, JournalEntry.ref_id == ref_id)).one()
        return rows[0] is not None and abs(rows[0] - rows[1]) < 0.01


# ----------------------------------------------- buying for head office stock
def test_bought_stock_waits_for_its_check_and_what_fails_goes_back_with_a_replacement():
    ho = _head_office()
    pid = _stocked_product("SUP-CHK", 2, 0)
    po = _buy(ho, pid, 5)
    assert po.shop_id == _ho_id() and po.status == "submitted" and po.tracking_no == "SUP-77"
    assert "SUP-CHK" in ho.get("/head-office").text          # under "Coming in"
    _arrive(ho, po.id)
    sc = _check_of(pid)
    assert (sc.qty, sc.status) == (5, "waiting")
    with _db() as db:
        assert stock_on_hand(db, pid, _ho_id()) == 5
    assert _free_at_ho(pid) == 0                             # not to be given out yet
    # some are fine, the rest go back; a reason is needed
    r = ho.post(f"/head-office/checks/{sc.id}", data={"result": "part", "ok_qty": "3", "reason": ""})
    assert r.status_code == 409 and "what is wrong" in r.text
    assert ho.post(f"/head-office/checks/{sc.id}", follow_redirects=False, data={
        "result": "part", "ok_qty": "3", "reason": "two frames cracked", "return_reason": "part",
        "replace": "1"}).status_code == 303
    sc = _check_of(pid)
    assert (sc.status, sc.ok_qty, sc.failed_qty) == ("done", 3, 2)
    with _db() as db:
        assert stock_on_hand(db, pid, _ho_id()) == 3
        ret = db.get(MaterialReturn, sc.return_id)
        assert (ret.qty, ret.outcome, ret.status) == (2, "supplier", "accepted")
        again = db.execute(select(PurchaseOrder).where(PurchaseOrder.id > po.id)
                           .order_by(PurchaseOrder.id.desc())).scalars().first()
        assert again.supplier_id == po.supplier_id and again.status == "submitted" and ret.number in again.note
        assert [(l.qty, l.unit_cost) for l in db.execute(select(POLine).where(POLine.po_id == again.id)).scalars()] == [(2, 50)]
    assert _free_at_ho(pid) == 3
    # a check cannot be done twice
    assert ho.post(f"/head-office/checks/{sc.id}", data={"result": "pass"}).status_code == 409


# ------------------------------------------------- moves with tracking codes
def test_stock_moves_have_a_tracking_code_and_the_shop_checks_what_arrives():
    ho = _head_office()
    pid = _checked_stock(ho, "SUP-MOVE", 4)
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": str(_ho_id()), "to_shop": "2", "lines": json.dumps([{"product_id": pid, "qty": 3}])})
    assert r.status_code == 303
    tr = _last(Transfer)
    sh = supply.shipment_of(_db(), "transfer", tr.id)
    assert sh.status == "packed" and sh.code.startswith("TRK-") and len(sh.code) == 12
    # handed to the courier later, with their number
    assert ho.post(f"/head-office/shipments/{sh.id}/courier", follow_redirects=False,
                   data={"courier": "DTDC", "courier_ref": "D123456"}).status_code == 303
    # anyone with the code sees where it is, without signing in and without prices
    page = TestClient(app).get(f"/track/{sh.code}")
    assert page.status_code == 200 and "On the way" in page.text and "D123456" in page.text
    assert "Product SUP-MOVE" in page.text and "₹" not in page.text and "Has it arrived" not in page.text
    assert TestClient(app).get(f"/track?code={sh.code.lower()[4:]}", follow_redirects=False).headers["location"] == f"/track/{sh.code}"
    # a shop's own parcel is received in the app, not confirmed from the link
    assert TestClient(app).post(f"/track/{sh.code}/confirm", data={"name": "x"}).status_code == 409
    with _shop_user(2) as shop:
        # the shop finds it by its code too
        assert shop.get(f"/stock-requests?ref={sh.code}", follow_redirects=False).headers["location"] == f"/track/{sh.code}"
        r = shop.post(f"/transfers/{tr.id}/receive", data={f"ok_{pid}": "2", "note": ""})
        assert r.status_code == 409 and "what was wrong" in r.text
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False,
                         data={f"ok_{pid}": "2", "note": "one frame cracked"}).status_code == 303
    with _db() as db:
        assert stock_on_hand(db, pid, 2) == 2 and stock_on_hand(db, pid, _ho_id()) == 1
        dmg = db.execute(select(Damage).where(Damage.product_id == pid)).scalars().one()
        assert (dmg.shop_id, dmg.qty) == (2, 1)
        sh = db.get(Shipment, sh.id)
        assert sh.status == "received" and "cracked" in sh.problem
    assert "cracked" in TestClient(app).get(f"/track/{sh.code}").text


def test_head_office_moves_stock_between_two_shops():
    ho = _head_office()
    pid = _stocked_product("SUP-S2S", 2, 5)
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": "2", "to_shop": "3", "courier": "Our own staff",
        "lines": json.dumps([{"product_id": pid, "qty": 2}])})
    assert r.status_code == 303
    tr = _last(Transfer)
    assert supply.shipment_of(_db(), "transfer", tr.id).status == "in_transit"
    assert ho.get(f"/transfers/{tr.id}").status_code == 200
    # more than is free is refused
    r = ho.post("/transfers/new", data={"from_shop": "2", "to_shop": "3",
                                         "lines": json.dumps([{"product_id": pid, "qty": 4}])})
    assert r.status_code == 400 and "only 3 of" in r.text
    with _shop_user(3) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    with _db() as db:
        assert (stock_on_hand(db, pid, 2), stock_on_hand(db, pid, 3)) == (3, 2)


# ------------------------------------------- bought for a shop, end to end
def test_bought_for_a_shop_is_checked_at_head_office_then_sent_and_followed():
    ho = _head_office()
    pid = _stocked_product("SUP-FOR2", 2, 0)
    po = _buy(ho, pid, 2, for_shop="2")
    with _db() as db:
        req = db.execute(select(StockRequest).where(StockRequest.po_id == po.id)).scalars().one()
    assert (req.shop_id, req.status, po.shop_id) == (2, "ordered", _ho_id())
    _arrive(ho, po.id)
    with _db() as db:
        req = db.get(StockRequest, req.id)
        assert req.status == "at_ho"
        # set aside for the shop: no stock check of its own, and not free for anyone else
        assert db.execute(select(StockCheck).where(StockCheck.product_id == pid)).first() is None
    assert _free_at_ho(pid) == 0
    assert ho.post(f"/head-office/requests/{req.id}/dispatch").status_code == 409     # check first
    with _db() as db:
        from optiflow.services import quality
        ticks = [k for k, _ in quality.inward_checks(db, db.get(StockRequest, req.id))]
    assert ho.post(f"/head-office/requests/{req.id}/check", follow_redirects=False,
                   data={"result": "pass", "tick": ticks}).status_code == 303
    assert ho.post(f"/head-office/requests/{req.id}/dispatch", follow_redirects=False,
                   data={"courier": "Professional Couriers", "courier_ref": "PC-9"}).status_code == 303
    with _db() as db:
        req = db.get(StockRequest, req.id)
        sh = supply.shipment_of(db, "transfer", req.transfer_id)
    assert req.status == "sent" and sh.status == "in_transit"
    page = TestClient(app).get(f"/track/{sh.code}").text
    for step in ("Asked for", "Ordered from the supplier", "Arrived at head office", "Checked and passed",
                 "Handed to the courier"):
        assert step in page, step
    with _shop_user(2) as shop:
        assert sh.code in shop.get("/stock-requests").text
        assert shop.post(f"/transfers/{req.transfer_id}/receive", follow_redirects=False).status_code == 303
    with _db() as db:
        assert db.get(StockRequest, req.id).status == "received"
        assert stock_on_hand(db, pid, 2) == 2


# ---------------------------------------------------------------- franchises
def test_a_franchise_is_billed_follows_its_parcel_by_link_and_pays():
    ho = _head_office()
    r = ho.post("/head-office/franchises", data={"name": "Eye Care Thrissur", "phone": "98"})
    assert r.status_code == 409 and "phone" in r.text
    assert ho.post("/head-office/franchises", follow_redirects=False, data={
        "name": "Eye Care Thrissur", "phone": "9847011223", "place": "Thrissur", "markup_pct": "20",
        "gstin": "32ABCDE1234F1Z5", "active": "1"}).status_code == 303
    f = _last(Franchise)
    assert f.code.startswith("FR") and f.markup_pct == 20
    pid = _stocked_product("SUP-FR", 2, 0)
    line = lambda q, price: json.dumps([{"product_id": pid, "qty": q, "unit_price": price}])  # noqa: E731
    # only checked head office stock can go
    r = ho.post("/head-office/franchise-supply/new", data={"franchise_id": str(f.id), "lines": line(1, 60)})
    assert r.status_code == 409 and "checked" in r.text
    _arrive(ho, _buy(ho, pid, 5).id)
    assert ho.post(f"/head-office/checks/{_check_of(pid).id}", data={"result": "pass"},
                   follow_redirects=False).status_code == 303
    with _db() as db:
        from optiflow.models import Product
        p = db.get(Product, pid)
        p.tax_rate = 0.12
        db.commit()
        assert supply.price_for(p, f) == round(p.cost * 1.2, 2)
    assert ho.get(f"/head-office/franchise-supply/new?franchise_id={f.id}").status_code == 200
    assert ho.post("/head-office/franchise-supply/new", follow_redirects=False, data={
        "franchise_id": str(f.id), "lines": line(2, 100), "courier": "DTDC", "courier_ref": "D-1"}).status_code == 303
    s = _last(FranchiseSupply)
    assert (s.subtotal, s.tax, s.total) == (200, 24, 224)
    assert _ledger_balanced("franchise_supply", s.id)
    with _db() as db:
        assert stock_on_hand(db, pid, _ho_id()) == 3
        sh = supply.shipment_of(db, "franchise", s.id)
    assert sh.status == "in_transit"
    bill = ho.get(f"/head-office/franchise-supply/{s.id}/print").text
    assert s.number in bill and "CGST" in bill and sh.code in bill
    # the franchise opens its link and confirms
    anon = TestClient(app)
    page = anon.get(f"/track/{sh.code}").text
    assert "Has it arrived" in page and "₹" not in page
    assert anon.post(f"/track/{sh.code}/confirm", data={"name": ""}).status_code == 409
    assert anon.post(f"/track/{sh.code}/confirm", follow_redirects=False,
                     data={"name": "Ravi", "problem": "one case dented"}).status_code == 303
    with _db() as db:
        sh = db.get(Shipment, sh.id)
        assert (sh.status, sh.received_by) == ("received", "Ravi") and "dented" in sh.problem
    assert anon.post(f"/track/{sh.code}/confirm", data={"name": "Ravi"}).status_code == 409
    # payment, and what is owed
    assert ho.post(f"/head-office/franchises/{f.id}/pay", follow_redirects=False,
                   data={"amount": "100", "method": "upi", "ref": "UTR1"}).status_code == 303
    with _db() as db:
        assert supply.balances(db)[f.id] == {"billed": 224, "paid": 100, "owed": 124}
    # a received parcel cannot be cancelled; one still on the way can, and its stock comes back
    assert ho.post(f"/head-office/franchise-supply/{s.id}/cancel", data={"why": "x"}).status_code == 409
    assert ho.post("/head-office/franchise-supply/new", follow_redirects=False, data={
        "franchise_id": str(f.id), "lines": line(1, 100)}).status_code == 303
    s2 = _last(FranchiseSupply)
    assert ho.post(f"/head-office/franchise-supply/{s2.id}/cancel", follow_redirects=False,
                   data={"why": "Wrong colour packed"}).status_code == 303
    with _db() as db:
        assert stock_on_hand(db, pid, _ho_id()) == 3
        assert supply.balances(db)[f.id]["owed"] == 124
        assert supply.shipment_of(db, "franchise", s2.id).status == "cancelled"
    page = ho.get(f"/head-office/franchises/{f.id}").text
    assert s.number in page and "124" in page


def test_head_office_opens_on_its_page_with_every_section():
    ho = _head_office()
    r = ho.get("/", follow_redirects=False)
    assert r.headers["location"] == "/head-office"
    page = ho.get("/head-office").text
    for tab in ("Shop requests", "Coming in", "To check", "Lab", "Parcels out", "Stock", "Franchises", "Done"):
        assert f">{tab} " in page or f">{tab}<" in page, tab
    for path in ("/head-office/buy", "/transfers/new", "/head-office/franchise-supply/new", "/track"):
        assert ho.get(path).status_code == 200, path
    # shops cannot reach head office's buying, checks or franchises
    with _shop_user(2) as shop:
        assert shop.get("/head-office/buy").status_code == 403
        assert shop.post("/head-office/franchises", data={"name": "x", "phone": "9847000000"}).status_code == 403
