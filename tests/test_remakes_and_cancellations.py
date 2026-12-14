"""After delivery: a free adjustment, a free recheck that leads to a free
doctor remake, a warranty remake. Before delivery: cancelling an order head
office has started on needs its approval, with a fee for cut lenses."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import select

from test_counter_workflows import _till_open, _order, _post_order, _stocked_product
from test_head_office import _head_office, _requests, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.models import (Account, CustomerAdvance, JournalEntry, JournalLine, LabJob, PurchaseOrder, SalesOrder,
                             SalesOrderLine, ServiceTicket, ShopNotice, StockRequest, StockReservation, Supplier,
                             Visit)
from optiflow.services import visits as visit_svc
from optiflow.services import stock_requests as req_svc


def _db():
    return get_sessionmaker("main")()


@_till_open(1)
def _delivered(shop, sku: str) -> SalesOrder:
    """A paid and delivered order: a frame and two -1.50 lenses."""
    frame = _stocked_product(sku + "-F", 1, 1)
    lens = _stocked_product(sku + "-L", 1, 2, kind="lens")
    o = _order(_post_order(shop, shop_id="1", customer_name="After Care", customer_phone="9846055555",
                           lines=json.dumps([{"product_id": frame, "qty": 1, "unit_price": 2000},
                                             {"product_id": lens, "qty": 2, "unit_price": 1000, "rx_eye": "ou",
                                              "rx_sph": "-1.5"}])))
    shop.post(f"/orders/{o.id}/collect", data={"amount": "4000", "method": "cash"})
    with _db() as db:
        lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalars().all()
    assert shop.post(f"/orders/{o.id}/deliver", follow_redirects=False,
                     data={f"deliver_{ln.id}": str(ln.qty) for ln in lines}).status_code == 303
    with _db() as db:
        return db.get(SalesOrder, o.id)


def test_free_adjustment_is_a_closed_service_ticket():
    with _shop_user(1) as shop:
        o = _delivered(shop, "AC-ALIGN")
        page = shop.get(f"/orders/{o.id}").text
        assert "Post-sale care" in page and "30-day window" in page
        assert shop.post(f"/orders/{o.id}/aftercare/alignment", data={"note": "temples bent in"},
                         follow_redirects=False).status_code == 303
    with _db() as db:
        t = db.execute(select(ServiceTicket).order_by(ServiceTicket.id.desc())).scalars().first()
        assert (t.status, t.charge, t.ticket_type, t.shop_id) == ("closed", 0.0, "adjustment", 1)
        assert o.number in t.description and "temples bent in" in t.description and t.sale_id


def test_power_complaint_gets_a_free_recheck_then_a_free_doctor_remake():
    with _shop_user(1) as shop:
        o = _delivered(shop, "AC-DOC")
        # no new power yet: no remake
        assert shop.post(f"/orders/{o.id}/remake", data={"kind": "doctor_remake"}).status_code == 409
        assert shop.post(f"/orders/{o.id}/aftercare/recheck", data={"complaint": "blurry far"},
                         follow_redirects=False).status_code == 303
        assert shop.post(f"/orders/{o.id}/aftercare/recheck", data={}).status_code == 409   # already waiting
        with _db() as db:
            v = db.execute(select(Visit).where(Visit.recheck_order_id == o.id)).scalars().one()
            assert v.stage == "test" and "Free recheck" in v.reason
            # the test and the doctor write the new power
            visit_svc.add_test(db, v, {"od_sphere": "-2", "os_sphere": "-1.75"})
            visit_svc.doctor_done(db, v, {"next": "shop"})
            db.commit()
        page = shop.get(f"/orders/{o.id}").text
        assert "Create doctor remake order" in page
        r = shop.post(f"/orders/{o.id}/remake", data={"kind": "doctor_remake"}, follow_redirects=False)
        assert r.status_code == 303, r.text
        new_id = int(r.headers["location"].rsplit("/", 1)[1])
        with _db() as db:
            new = db.get(SalesOrder, new_id)
            assert (new.parent_order_id, new.remake_type, new.total) == (o.id, "doctor_remake", 0)
            assert new.is_customer_own_frame and o.number in new.cof_details
            assert new.workflow_stage == "submitted_to_ho"
            lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == new.id)
                               .order_by(SalesOrderLine.id)).scalars().all()
            # the eyes now differ: one line each, with the doctor's power, free
            assert [(l.rx_eye, l.rx_sph, l.qty, l.unit_price) for l in lines] == [
                ("od", -2.0, 1, 0), ("os", -1.75, 1, 0)]
            (req,) = [r for r in req_svc.for_order(db, new.id)]
            assert req.status == "pending"
            assert db.execute(select(LabJob).where(LabJob.order_id == new.id)).scalars().first()
        page = shop.get(f"/orders/{new_id}").text
        assert "Doctor remake" in page and o.number in page
        # only one at a time
        assert shop.post(f"/orders/{o.id}/remake", data={"kind": "doctor_remake"}).status_code == 409


def test_recheck_window_closes():
    with _shop_user(1) as shop:
        o = _delivered(shop, "AC-LATE")
        with _db() as db:
            db.get(SalesOrder, o.id).delivered_at = datetime.utcnow() - timedelta(days=45)
            db.commit()
        assert shop.post(f"/orders/{o.id}/aftercare/recheck", data={}).status_code == 409
        assert "window ended" in shop.get(f"/orders/{o.id}").text
        # a lens defect is still a warranty remake
        assert shop.post(f"/orders/{o.id}/remake", data={"kind": "warranty_remake"}).status_code == 409  # say what
        r = shop.post(f"/orders/{o.id}/remake", data={"kind": "warranty_remake", "reason": "coating peeling"},
                      follow_redirects=False)
        assert r.status_code == 303, r.text
        with _db() as db:
            new = db.get(SalesOrder, int(r.headers["location"].rsplit("/", 1)[1]))
            assert (new.remake_type, new.total, new.remake_reason) == ("warranty_remake", 0, "coating peeling")
            (line,) = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == new.id)).scalars()
            assert (line.rx_eye, line.rx_sph, line.qty) == ("ou", -1.5, 2)


@_till_open(1)
def _in_progress(shop, sku: str, paid: int = 1000):
    """An order (total 3500) with 1000 paid whose lenses head office has already bought."""
    lens = _stocked_product(sku, 2, 0, kind="lens")
    frame = _stocked_product(sku + "-F", 1, 1)
    with _db() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    o = _order(_post_order(shop, shop_id="1", customer_name="Cancel Me", customer_phone="9846066666",
                           lines=json.dumps([{"product_id": frame, "qty": 1, "unit_price": 1500},
                                             {"product_id": lens, "qty": 2, "unit_price": 1000, "rx_eye": "ou",
                                              "rx_sph": "-3"}])))
    if paid:
        shop.post(f"/orders/{o.id}/collect", data={"amount": str(paid), "method": "cash"})
    (req,) = _requests(o.id)
    ho = _head_office()
    assert ho.post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(sup)},
                   follow_redirects=False).status_code == 303
    return o, req.id, frame, ho


def test_a_pending_request_order_still_cancels_at_once():
    lens = _stocked_product("AC-QUICK", 2, 0, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": lens, "qty": 1, "unit_price": 900}])))
        assert shop.post(f"/orders/{o.id}/cancel", follow_redirects=False).status_code == 303
    with _db() as db:
        assert db.get(SalesOrder, o.id).status == "cancelled"


@_till_open(1)
def test_cancelling_an_order_in_progress_needs_head_office():
    with _shop_user(1) as shop:
        o, rid, frame, ho = _in_progress(shop, "AC-CANCEL")
        page = shop.get(f"/orders/{o.id}").text
        assert "Ask head office to cancel" in page
        assert shop.post(f"/orders/{o.id}/cancel", data={}).status_code == 409           # a reason is needed
        assert shop.post(f"/orders/{o.id}/cancel", data={"reason": "customer moved away"},
                         follow_redirects=False).status_code == 303
        with _db() as db:
            got = db.get(SalesOrder, o.id)
            assert (got.status, got.cancel_state) == ("open", "pending_ho")
            ho_id = req_svc.head_office_shop(db).id
            assert db.execute(select(ShopNotice).where(ShopNotice.shop_id == ho_id,
                                                       ShopNotice.kind == "cancel_request")).first()
        assert "Waiting for head office" in shop.get(f"/orders/{o.id}").text
        # head office sees it; a refusal needs a reason
        assert "customer moved away" in ho.get("/head-office").text
        assert ho.post(f"/head-office/orders/{o.id}/cancel", data={"decision": "reject"}).status_code == 409
        # a fee above the order total is refused
        assert ho.post(f"/head-office/orders/{o.id}/cancel", data={
            "decision": "approve", "cut_lens_fee": "5000", "method": "cash"}).status_code == 409
        r = ho.post(f"/head-office/orders/{o.id}/cancel", follow_redirects=False, data={
            "decision": "approve", "cut_lens_fee": "300", "method": "cash", "reply": "lenses were cut"})
        assert r.status_code == 303, r.text
    with _db() as db:
        got = db.get(SalesOrder, o.id)
        assert (got.status, got.cancel_state, got.cut_lens_fee) == ("cancelled", "approved", 300)
        adv = db.execute(select(CustomerAdvance).where(CustomerAdvance.order_id == o.id)).scalars().one()
        assert (adv.refunded, round(adv.amount - adv.applied - adv.refunded, 2)) == (700, 0)
        # the fee is income, the refund left the till
        je = db.execute(select(JournalEntry).where(JournalEntry.source == "order_cancel")).scalars().all()[-1]
        rows = {(jl.account_code if hasattr(jl, "account_code") else jl.account_id): (jl.debit, jl.credit)
                for jl in db.execute(select(JournalLine).where(JournalLine.entry_id == je.id)).scalars()}
        assert sum(d for d, _ in rows.values()) == sum(c for _, c in rows.values()) == 1000
        # the frame is free again, the bought lenses are flagged to head office
        assert not db.execute(select(StockReservation).where(StockReservation.order_id == o.id,
                                                             StockReservation.status == "active")).first()
        n = db.execute(select(ShopNotice).where(ShopNotice.shop_id == ho_id, ShopNotice.kind == "urgent")
                       .order_by(ShopNotice.id.desc())).scalars().first()
        po = db.get(PurchaseOrder, db.get(StockRequest, rid).po_id)
        assert n and po.number in n.body and o.number in n.title
        answer = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 1, ShopNotice.kind == "cancel_answer")
                            .order_by(ShopNotice.id.desc())).scalars().first()
        assert "300.00" in answer.body and "700.00" in answer.body


def test_a_fee_above_what_was_paid_is_owed_by_the_customer():
    with _shop_user(1) as shop:
        o, rid, frame, ho = _in_progress(shop, "AC-UNPAID", paid=0)
        shop.post(f"/orders/{o.id}/cancel", data={"reason": "customer gone"})
        r = ho.post(f"/head-office/orders/{o.id}/cancel", follow_redirects=False, data={
            "decision": "approve", "cut_lens_fee": "800", "method": "cash"})
        assert r.status_code == 303, r.text
    with _db() as db:
        got = db.get(SalesOrder, o.id)
        assert (got.status, got.cancel_state, got.cut_lens_fee) == ("cancelled", "approved", 800)
        je = db.execute(select(JournalEntry).where(JournalEntry.source == "order_cancel",
                                                   JournalEntry.ref_type == "sales_order",
                                                   JournalEntry.ref_id == o.id)).scalars().one()
        rows = {db.get(Account, jl.account_id).code: (jl.debit, jl.credit)
                for jl in db.execute(select(JournalLine).where(JournalLine.entry_id == je.id)).scalars()}
        assert rows == {"1200": (800, 0), "4100": (0, 800)}
        answer = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 1, ShopNotice.kind == "cancel_answer")
                            .order_by(ShopNotice.id.desc())).scalars().first()
        assert "Balance fee due from customer: 800.00" in answer.body


def test_head_office_can_refuse_to_cancel():
    with _shop_user(1) as shop:
        o, rid, frame, ho = _in_progress(shop, "AC-REFUSE")
        shop.post(f"/orders/{o.id}/cancel", data={"reason": "changed mind"})
        assert ho.post(f"/head-office/orders/{o.id}/cancel", follow_redirects=False,
                       data={"decision": "reject", "reply": "glasses already made"}).status_code == 303
        with _db() as db:
            got = db.get(SalesOrder, o.id)
            assert (got.status, got.cancel_state) == ("open", "rejected")
            assert db.execute(select(StockReservation).where(StockReservation.order_id == o.id,
                                                             StockReservation.status == "active")).first()
        assert "did not approve" in shop.get(f"/orders/{o.id}").text
