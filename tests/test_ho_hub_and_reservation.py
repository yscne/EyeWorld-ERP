"""Head office as a warehouse that buys, checks and sends on but never sells;
frames held for the order that sold them; the customer's own frame; several
shops' requests on one purchase order."""
from __future__ import annotations

import json

from sqlalchemy import select

from ho_helpers import checked_at_ho
from test_counter_workflows import _till_open, _admin, _order, _post_order, _sell, _stocked_product
from test_head_office import _head_office, _requests, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.models import (PurchaseOrder, POLine, SalesOrder, SalesOrderLine, StockMove, StockRequest,
                             StockReservation, Supplier, Transfer)
from optiflow.services import reservations
from optiflow.services import stock_requests as req_svc
from optiflow.services.common import stock_on_hand


def _db():
    return get_sessionmaker("main")()


def _ho_id() -> int:
    with _db() as db:
        return req_svc.head_office_shop(db).id


def _sup() -> int:
    with _db() as db:
        return db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id


def _active_holds(order_id: int) -> list[tuple[int, int, float]]:
    with _db() as db:
        return [(r.shop_id, r.product_id, r.qty) for r in db.execute(select(StockReservation).where(
            StockReservation.order_id == order_id, StockReservation.status == "active")).scalars()]


# ------------------------------------------------------------ never sells
def test_head_office_cannot_sell_quote_or_see_patients():
    ho_id = _ho_id()
    admin = _admin()
    pid = _stocked_product("HUB-NOSALE", ho_id, 5)
    assert _sell(admin, pid, 1, shop_id=ho_id).status_code == 403
    assert _post_order(admin, shop_id=str(ho_id)).status_code == 403
    assert admin.post("/quotations", data={"shop_id": str(ho_id), "lines": "[]"}).status_code == 403
    assert admin.post("/visits", data={"shop_id": str(ho_id), "customer_id": "1"}).status_code == 403
    with _db() as db:
        assert stock_on_hand(db, pid, ho_id) == 5        # nothing left the warehouse
    # the shop pickers of the selling screens leave it out; stock screens offer it
    for path in ("/orders/new", "/quotations/new"):
        assert f'<option value="{ho_id}"' not in admin.get(path).text.split('id="shopSel"')[-1].split("</select>")[0]
    assert f'value="{ho_id}"' in admin.get("/purchasing/new").text


def test_head_office_receives_and_sends_stock_on_to_a_shop():
    ho_id, sup = _ho_id(), _sup()
    pid = _stocked_product("HUB-GIVE", 2, 0)
    ho = _head_office()
    # head office buys into its own warehouse
    r = ho.post("/purchasing/new", follow_redirects=False, data={
        "supplier_id": str(sup), "shop_id": str(ho_id),
        "lines": json.dumps([{"product_id": pid, "qty": 4, "unit_cost": 30}])})
    assert r.status_code == 303, r.text
    with _db() as db:
        po = db.execute(select(PurchaseOrder).order_by(PurchaseOrder.id.desc())).scalars().first()
        assert po.shop_id == ho_id
    assert ho.post(f"/purchasing/grn/{po.id}", follow_redirects=False, data={
        "lines": json.dumps([{"product_id": pid, "qty": 4, "unit_cost": 30}])}).status_code == 303
    # nothing can be given out before it is checked
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": str(ho_id), "to_shop": "2", "lines": json.dumps([{"product_id": pid, "qty": 3}])})
    assert r.status_code == 400 and "only 0 of" in r.text
    from optiflow.models import StockCheck
    with _db() as db:
        sc = db.execute(select(StockCheck).where(StockCheck.product_id == pid)).scalars().one()
    assert ho.post(f"/head-office/checks/{sc.id}", data={"result": "pass"}, follow_redirects=False).status_code == 303
    # ...and gives it to shop 2, and moves stock between shops
    r = ho.post("/transfers/new", follow_redirects=False, data={
        "from_shop": str(ho_id), "to_shop": "2", "lines": json.dumps([{"product_id": pid, "qty": 3}])})
    assert r.status_code == 303, r.text
    with _db() as db:
        tr = db.execute(select(Transfer).order_by(Transfer.id.desc())).scalars().first()
        assert (tr.from_shop, tr.to_shop) == (ho_id, 2)
        assert stock_on_hand(db, pid, ho_id) == 4


# ----------------------------------------------------------- held frames
def test_a_frame_on_an_order_is_held_until_delivered_or_cancelled():
    pid = _stocked_product("HUB-HOLD", 1, 1)
    admin = _admin()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 2000}])))
        assert _active_holds(o.id) == [(1, pid, 1)]
        assert "Held for this order" in shop.get(f"/orders/{o.id}").text
        # the till cannot sell it, the shop's stock list shows none free, it cannot be sent away
        r = _sell(admin, pid, 1, shop_id=1)
        assert r.status_code == 409 and o.number in r.text
        with _db() as db:
            assert req_svc.available_map(db, 1).get(pid, 0) == 0
        ho = _head_office()
        r = ho.post("/transfers/new", data={"from_shop": "1", "to_shop": "2",
                                            "lines": json.dumps([{"product_id": pid, "qty": 1}])})
        assert r.status_code == 400 and "only 0 of" in r.text
        # a second order for it cannot hold it too: it asks head office instead
        o2 = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 2000}])))
        assert _active_holds(o2.id) == [] and _requests(o2.id)
        # cancelling frees it for the till again
        assert shop.post(f"/orders/{o.id}/cancel", follow_redirects=False).status_code == 303
        assert _active_holds(o.id) == []
        with _db() as db:
            assert db.get(SalesOrder, o.id).status == "cancelled"
        assert _sell(admin, pid, 1, shop_id=1).status_code == 303


@_till_open(1)
def test_delivery_uses_up_the_hold():
    pid = _stocked_product("HUB-DELIVER", 1, 2)
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 500}])))
        shop.post(f"/orders/{o.id}/collect", data={"amount": "500", "method": "cash"})
        with _db() as db:
            line = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalars().one()
        assert shop.post(f"/orders/{o.id}/deliver", data={f"deliver_{line.id}": "1"},
                         follow_redirects=False).status_code == 303
        with _db() as db:
            assert stock_on_hand(db, pid, 1) == 1
            res = db.execute(select(StockReservation).where(StockReservation.order_id == o.id)).scalars().one()
            assert res.status == "consumed"
            assert db.get(SalesOrder, o.id).workflow_stage == "delivered"
            assert reservations.held(db, 1).get(pid, 0) == 0


# -------------------------------------------------------- own frame (COF)
@_till_open(1)
def test_customer_own_frame_takes_no_stock_and_shows_on_the_papers():
    lens = _stocked_product("HUB-COF-LENS", 1, 4, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", own_frame="1", lab_job="1", customer_name="Meera COF", customer_phone="9847000111",
                               own_frame_details="Ray-Ban RB5154 black, scratch on left temple",
                               lines=json.dumps([{"product_id": lens, "qty": 2, "unit_price": 800,
                                                  "rx_eye": "ou", "rx_sph": "-1.25"}])))
        with _db() as db:
            got = db.get(SalesOrder, o.id)
            assert got.is_customer_own_frame and "RB5154" in got.cof_details
            before = db.execute(select(StockMove).where(StockMove.shop_id == 1)).scalars().all()
        page = shop.get(f"/orders/{o.id}").text
        assert "Customer's own frame" in page and "scratch on left temple" in page
        assert "RB5154" in shop.get("/lab/jobs").text
        shop.post(f"/orders/{o.id}/collect", data={"amount": "1600", "method": "cash"})
        with _db() as db:
            line = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalars().one()
        assert shop.post(f"/orders/{o.id}/deliver", data={f"deliver_{line.id}": "2"},
                         follow_redirects=False).status_code == 303
        with _db() as db:
            after = db.execute(select(StockMove).where(StockMove.shop_id == 1)).scalars().all()
            moved = {m.product_id for m in after[len(before):]}
            assert moved == {lens}                      # only the lenses left the shelf
        # the edit form keeps the own frame ticked
        assert 'name="own_frame" value="1" checked' in shop.get(f"/orders/{o.id}/edit").text \
            or shop.get(f"/orders/{o.id}/edit").status_code in (303, 409)


# ------------------------------------------------- several shops, one PO
def test_several_shops_requests_go_on_one_purchase_order_to_head_office():
    ho_id, sup = _ho_id(), _sup()
    pid = _stocked_product("HUB-TOGETHER", 2, 0, kind="lens")
    ho = _head_office()
    rids = []
    for shop_id in (1, 3):
        with _shop_user(shop_id) as shop:
            o = _order(_post_order(shop, shop_id=str(shop_id), lines=json.dumps([
                {"product_id": pid, "qty": 1, "unit_price": 700}])))
            (req,) = _requests(o.id)
            rids.append(req.id)
    assert "Order several together" in ho.get("/head-office").text
    r = ho.post("/head-office/order-together", follow_redirects=False,
                data={"supplier_id": str(sup), "req_id": [str(i) for i in rids]})
    assert r.status_code == 303, r.text
    with _db() as db:
        reqs = [db.get(StockRequest, i) for i in rids]
        assert {q.status for q in reqs} == {"ordered"} and len({q.po_id for q in reqs}) == 1
        po = db.get(PurchaseOrder, reqs[0].po_id)
        assert (po.shop_id, po.supplier_id, po.status) == (ho_id, sup, "submitted")
        lines = db.execute(select(POLine).where(POLine.po_id == po.id)).scalars().all()
        assert sorted(pl.qty for pl in lines) == [1, 1]
        assert all(pl.request_line_id and pl.source_so_line_id for pl in lines)
        # each shop follows its own reference
        assert reqs[0].ref_no != reqs[1].ref_no and all(q.ref_no.startswith("HO-") for q in reqs)
        for q in reqs:
            assert db.get(SalesOrder, q.order_id).workflow_stage == "sourcing"
    # the goods arrive at head office, are checked and go to each shop
    assert ho.post(f"/head-office/po/{po.id}/receive", follow_redirects=False).status_code == 303
    with _db() as db:
        assert stock_on_hand(db, pid, ho_id) == 2
        for i in rids:
            req = db.get(StockRequest, i)
            assert req.status == "at_ho"
            assert db.get(SalesOrder, req.order_id).workflow_stage == "inward_qc"
            checked_at_ho(db, req)
            req_svc.dispatch(db, req, 1)
        db.commit()
        for i, shop_id in zip(rids, (1, 3)):
            req = db.get(StockRequest, i)
            tr = db.get(Transfer, req.transfer_id)
            assert (req.status, tr.from_shop, tr.to_shop) == ("sent", ho_id, shop_id)
            assert db.get(SalesOrder, req.order_id).workflow_stage == "in_transit_to_branch"
    # shop 1 receives: its order's lens is now held for it there
    with _shop_user(1) as shop:
        assert shop.post(f"/stock-requests/{rids[0]}/receive", follow_redirects=False).status_code == 303
    with _db() as db:
        oid = db.get(StockRequest, rids[0]).order_id
        assert _active_holds(oid) == [(1, pid, 1)]
        assert db.get(SalesOrder, oid).workflow_stage == "ready_for_pickup"


def test_a_shop_frame_goes_to_head_office_for_fitting():
    ho_id, sup = _ho_id(), _sup()
    frame = _stocked_product("HUB-FIT-FRAME", 1, 1)
    lens = _stocked_product("HUB-FIT-LENS", 2, 0, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": frame, "qty": 1, "unit_price": 1500},
            {"product_id": lens, "qty": 2, "unit_price": 900, "rx_eye": "ou", "rx_sph": "-2"}])))
        assert (1, frame, 1) in _active_holds(o.id)
        # nothing is coming to head office yet: no button
        assert "Send the frame to head office" not in shop.get(f"/orders/{o.id}").text
        (req,) = _requests(o.id)
        ho = _head_office()
        assert ho.post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(sup)},
                       follow_redirects=False).status_code == 303
        assert "Send the frame to head office" in shop.get(f"/orders/{o.id}").text
        assert shop.post(f"/orders/{o.id}/send-for-fitting", follow_redirects=False).status_code == 303
        with _db() as db:
            tr = db.execute(select(Transfer).where(Transfer.order_id == o.id)).scalars().one()
            assert (tr.from_shop, tr.to_shop, tr.status) == (1, ho_id, "in_transit")
            # the hold went with it
            assert (ho_id, frame, 1) in _active_holds(o.id)
        assert shop.post(f"/orders/{o.id}/send-for-fitting").status_code == 409


def test_an_old_unmarked_head_office_shop_becomes_the_warehouse_again():
    from optiflow.models import Shop
    with _db() as db:
        ho = req_svc.head_office_shop(db)
        old_code, ho.code, ho.is_head_office, ho.active = ho.code, "HO", False, False
        db.commit()
        again = req_svc.head_office_shop(db)
        assert again.id == ho.id and again.is_head_office and again.active
        db.flush()
        assert db.execute(select(Shop).where(Shop.is_head_office == True)).scalars().all() == [again]  # noqa: E712
        again.code = old_code
        db.commit()


def test_no_fitting_button_once_the_lab_has_started():
    from ho_helpers import checked_at_ho
    from optiflow.models import LabJob
    sup = _sup()
    frame = _stocked_product("HUB-NOFIT-F", 1, 1)
    lens = _stocked_product("HUB-NOFIT-L", 2, 0, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", customer_name="No Fit", customer_phone="9846077777",
                               lines=json.dumps([{"product_id": frame, "qty": 1, "unit_price": 1500},
                                                 {"product_id": lens, "qty": 2, "unit_price": 900, "rx_eye": "ou",
                                                  "rx_sph": "-2"}])))
        (req,) = _requests(o.id)
        _head_office().post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(sup)})
        assert "Send the frame to head office" in shop.get(f"/orders/{o.id}").text
        with _db() as db:
            checked_at_ho(db, db.get(StockRequest, req.id))
            job = db.execute(select(LabJob).where(LabJob.order_id == o.id)).scalars().one()
            job.status = "edged"
            db.commit()
        assert "Send the frame to head office" not in shop.get(f"/orders/{o.id}").text
