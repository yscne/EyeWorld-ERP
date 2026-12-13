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


# ------------------------------------------- what can go wrong on the way
def _shop_order(shop, sku: str, qty: int = 2):
    """A shop-1 order for lenses head office must buy; returns (order id, request id, product id)."""
    from test_counter_workflows import _order, _post_order
    from test_head_office import _requests
    lens = _stocked_product(sku, 2, 0, kind="lens")
    o = _order(_post_order(shop, shop_id="1", customer_name=f"Cust {sku}", customer_phone="98460" + sku[-5:].rjust(5, "0"),
                           lines=json.dumps([{"product_id": lens, "qty": qty, "unit_price": 900, "rx_eye": "ou",
                                              "rx_sph": "-1", "rx_cyl": "", "rx_axis": ""}])))
    (req,) = _requests(o.id)
    return o.id, req.id, lens


def test_a_part_delivery_stays_with_the_shop_that_asked():
    ho = _head_office()
    with _shop_user(1) as shop:
        oid, rid, lens = _shop_order(shop, "PART-00001")
    assert ho.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(_sup())},
                   follow_redirects=False).status_code == 303
    with _db() as db:
        po_id = db.get(StockRequest, rid).po_id
    r = ho.post(f"/purchasing/grn/{po_id}", follow_redirects=False,
                data={"lines": json.dumps([{"product_id": lens, "qty": 1, "unit_cost": 40}])})
    assert r.status_code in (200, 303), r.text
    with _db() as db:
        assert stock_on_hand(db, lens, _ho_id()) == 1 and db.get(StockRequest, rid).status == "ordered"
    assert _free_at_ho(lens) == 0      # not to be sent to anyone else meanwhile


def test_supplier_cannot_supply_puts_the_request_back_and_tells_the_shop():
    from optiflow.models import SalesOrder, ShopNotice
    ho = _head_office()
    with _shop_user(1) as shop:
        oid, rid, lens = _shop_order(shop, "NOSUP-0001")
    ho.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(_sup())})
    with _db() as db:
        po_id = db.get(StockRequest, rid).po_id
    assert ho.post(f"/head-office/requests/{rid}/unavailable", data={"reply": ""}).status_code == 409
    assert ho.post(f"/head-office/requests/{rid}/unavailable", follow_redirects=False,
                   data={"reply": "Out of stock till March"}).status_code == 303
    with _db() as db:
        req, po = db.get(StockRequest, rid), db.get(PurchaseOrder, po_id)
        assert (req.status, req.po_id, po.status) == ("pending", None, "cancelled")
        assert db.get(SalesOrder, oid).workflow_stage == "submitted_to_ho"
        n = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 1).order_by(ShopNotice.id.desc())).scalars().first()
        assert "cannot supply" in n.title and "March" in n.body
    # bought elsewhere instead
    assert ho.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(_sup())},
                   follow_redirects=False).status_code == 303


def test_a_refused_request_hands_the_order_back_to_the_shop():
    from optiflow.models import SalesOrder, ShopNotice
    ho = _head_office()
    with _shop_user(1) as shop:
        oid, rid, lens = _shop_order(shop, "REFUSE-001")
        assert ho.post(f"/head-office/requests/{rid}/reject", follow_redirects=False,
                       data={"reply": "Discontinued; offer the 1.60 instead"}).status_code == 303
        with _db() as db:
            assert db.get(SalesOrder, oid).workflow_stage == "draft"
            n = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 1).order_by(ShopNotice.id.desc())).scalars().first()
            assert "Discontinued" in n.body and n.link == f"/orders/{oid}"


def test_a_missing_item_is_lost_not_damaged_and_a_replacement_is_asked_for():
    from optiflow.models import ShopNotice
    ho = _head_office()
    pid = _stocked_product("MISSING-1", 2, 3)
    ho.post("/transfers/new", data={"from_shop": "2", "to_shop": "3", "lines": json.dumps([{"product_id": pid, "qty": 3}])})
    tr = _last(Transfer)
    with _shop_user(3) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False, data={
            f"ok_{pid}": "2", "note": "box had only two", "what": "missing", "replace": "1"}).status_code == 303
    with _db() as db:
        dmg = db.execute(select(Damage).where(Damage.product_id == pid)).scalars().one()
        assert (dmg.reason, dmg.qty, dmg.shop_id) == ("lost", 1, 3)
        again = db.execute(select(StockRequest).where(StockRequest.shop_id == 3).order_by(StockRequest.id.desc())).scalars().first()
        assert again.status == "pending" and again.note.startswith("Replacement")
        n = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 2).order_by(ShopNotice.id.desc())).scalars().first()
        assert "left behind" in n.body and again.number in n.body


def test_the_shop_sees_open_requests_first_and_late_suppliers():
    from datetime import datetime, timedelta
    ho = _head_office()
    with _shop_user(1) as shop:
        oid, rid, lens = _shop_order(shop, "LATE-00001")
        past = (datetime.utcnow() - timedelta(days=2)).strftime("%d/%m/%Y")
        ho.post(f"/head-office/requests/{rid}/order", data={"supplier_id": str(_sup()), "expected": past})
        page = shop.get("/stock-requests").text
        assert "Late: the supplier was due 2 days ago" in page
        with _db() as db:
            num = db.get(StockRequest, rid).number
        assert num not in shop.get("/stock-requests?show=done").text
        assert num in shop.get("/stock-requests?show=all").text


# ----------------------------------- own frame, courier claims, chasing
def test_own_frame_lenses_go_to_the_shop_lab_and_are_fitted_there():
    from optiflow.models import LabJob, SalesOrder, SalesOrderLine
    from optiflow.services import quality
    from test_counter_workflows import _order, _post_order
    from test_head_office import _requests
    ho = _head_office()
    lens = _stocked_product("COF-LENS1", 2, 0, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", customer_name="Own Frame", customer_phone="9846071111",
                               own_frame="1", own_frame_details="Ray-Ban tortoise, scratch on left temple",
                               lines=json.dumps([{"product_id": lens, "qty": 2, "unit_price": 900, "rx_eye": "ou",
                                                  "rx_sph": "-2", "rx_cyl": "-0.5", "rx_axis": "90"}])))
        (req,) = _requests(o.id)
        assert "Head office checks the lenses and sends them here" in shop.get(f"/orders/{o.id}").text
        ho.post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(_sup())})
        with _db() as db:
            po_id = db.get(StockRequest, req.id).po_id
            ticks = [k for k, _ in quality.inward_checks(db, db.get(StockRequest, req.id))]
        ho.post(f"/head-office/po/{po_id}/receive")
        assert ho.post(f"/head-office/requests/{req.id}/check", follow_redirects=False,
                       data={"result": "pass", "tick": ticks}).status_code == 303
        with _db() as db:
            job = db.execute(select(LabJob).where(LabJob.order_id == o.id)).scalars().one()
            assert job.lab_shop_id is None and job.lab_name == "Shop lab" and job.status == "ordered"
            assert db.get(SalesOrder, o.id).workflow_stage == "in_transit_to_branch"
        assert job.number not in ho.get("/head-office").text.split('id="lab"')[1].split("</section>")[0]
        # the lenses arrive: to the shop's lab, the customer is not told yet
        assert shop.post(f"/orders/{o.id}/parcel", data={"result": "intact"}, follow_redirects=False).status_code == 303
        with _db() as db:
            assert db.get(SalesOrder, o.id).workflow_stage == "sent_to_lab"
            assert db.get(LabJob, job.id).status == "ordered"
            assert stock_on_hand(db, lens, 1) == 2
        assert "send them with the customer's frame to the shop lab" in shop.get(f"/orders/{o.id}").text
        for st in ("surfaced", "edged", "fitted"):
            assert shop.post(f"/lab/jobs/{job.id}/status", data={"status": st}, follow_redirects=False).status_code == 303
        good = {"od_sph": "-2", "od_cyl": "-0.5", "od_axis": "90", "os_sph": "-2", "os_cyl": "-0.5", "os_axis": "90"}
        assert shop.post(f"/lab/jobs/{job.id}/check", follow_redirects=False, data={
            "result": "pass", "tick": ["edge_polish", "no_scratch", "alignment"], **good}).status_code == 303
        with _db() as db:
            assert db.get(SalesOrder, o.id).workflow_stage == "ready_for_pickup"
            assert db.get(LabJob, job.id).status == "ready"


def _short_parcel(sku: str, what: str):
    """Shop 2 sends 3 to shop 3; 1 arrives damaged or goes missing."""
    from optiflow.models import ParcelProblem
    ho = _head_office()
    pid = _stocked_product(sku, 2, 3)
    ho.post("/transfers/new", data={"from_shop": "2", "to_shop": "3", "courier": "DTDC", "courier_ref": "D9",
                                    "lines": json.dumps([{"product_id": pid, "qty": 3}])})
    tr = _last(Transfer)
    with _shop_user(3) as shop:
        shop.post(f"/transfers/{tr.id}/receive", data={f"ok_{pid}": "2", "note": "one short", "what": what})
    with _db() as db:
        pp = db.execute(select(ParcelProblem).where(ParcelProblem.product_id == pid)).scalars().one()
    return ho, pid, pp


def test_a_courier_claim_is_filed_and_paid():
    ho, pid, pp = _short_parcel("CLAIM-001", "damaged")
    assert (pp.kind, pp.status, pp.qty, pp.value) == ("damaged", "open", 1, 40)
    page = ho.get("/head-office").text
    assert "To chase" in page and "CLAIM-001" in page and "Claim from the courier" in page
    assert ho.post(f"/head-office/problems/{pp.id}/paid", data={"amount": "40", "method": "bank"}).status_code == 409
    assert ho.post(f"/head-office/problems/{pp.id}/claim", data={"amount": "0"}).status_code == 409
    assert ho.post(f"/head-office/problems/{pp.id}/claim", follow_redirects=False,
                   data={"amount": "40", "ref": "DTDC-CL-7"}).status_code == 303
    assert ho.post(f"/head-office/problems/{pp.id}/paid", follow_redirects=False,
                   data={"amount": "35", "method": "bank"}).status_code == 303
    from optiflow.models import Damage, ParcelProblem
    with _db() as db:
        pp = db.get(ParcelProblem, pp.id)
        assert (pp.status, pp.recovered) == ("recovered", 35)
        assert db.get(Damage, pp.damage_id).status == "written_off"
    assert _ledger_balanced("parcel_problem", pp.id)


def test_missing_goods_are_found_or_the_claim_is_refused():
    from optiflow.models import Damage, ParcelProblem
    ho, pid, pp = _short_parcel("FOUND-001", "missing")
    assert ho.post(f"/head-office/problems/{pp.id}/found", follow_redirects=False).status_code == 303
    with _db() as db:
        assert db.get(ParcelProblem, pp.id).status == "found"
        assert db.get(Damage, pp.damage_id).status == "recovered"
        assert stock_on_hand(db, pid, 3) == 3          # back in the shop's stock
    ho, pid, pp = _short_parcel("REFUSE-002", "missing")
    ho.post(f"/head-office/problems/{pp.id}/claim", data={"amount": "40"})
    assert ho.post(f"/head-office/problems/{pp.id}/found", follow_redirects=False).status_code == 303   # still possible after claiming
    ho, pid, pp = _short_parcel("REFUSE-003", "damaged")
    assert ho.post(f"/head-office/problems/{pp.id}/found").status_code == 409   # damaged goods are not "found"
    ho.post(f"/head-office/problems/{pp.id}/claim", data={"amount": "40"})
    assert ho.post(f"/head-office/problems/{pp.id}/refused", follow_redirects=False,
                   data={"why": "not insured"}).status_code == 303
    with _db() as db:
        pp = db.get(ParcelProblem, pp.id)
        assert pp.status == "written_off" and "not insured" in pp.outcome
    with _shop_user(1) as shop:
        assert shop.post(f"/head-office/problems/{pp.id}/write-off").status_code == 403


def test_late_and_part_delivered_suppliers_are_on_the_chase_list():
    from datetime import datetime, timedelta
    ho = _head_office()
    pid = _stocked_product("CHASE-001", 2, 0)
    past = (datetime.utcnow() - timedelta(days=4)).strftime("%d/%m/%Y")
    r = ho.post("/head-office/buy", follow_redirects=False, data={
        "supplier_id": str(_sup()), "for_shop": "", "expected": past,
        "lines": json.dumps([{"product_id": pid, "qty": 4, "unit_cost": 50}])})
    assert r.status_code == 303
    po = _last(PurchaseOrder)
    page = ho.get("/head-office").text
    chase = page.split('id="chase"')[1].split("</section>")[0]
    assert po.number in chase and "4 days late" in chase and "Still to come: 4 × Product CHASE-001" in chase
    ho.post(f"/purchasing/grn/{po.id}", data={"lines": json.dumps([{"product_id": pid, "qty": 1, "unit_cost": 50}])})
    chase = ho.get("/head-office").text.split('id="chase"')[1].split("</section>")[0]
    assert "part arrived" in chase and "Still to come: 3 × Product CHASE-001" in chase
