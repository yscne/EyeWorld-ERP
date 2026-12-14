"""Glasses made at head office: goods check on arrival (fail: back to the
supplier, replacement asked for), the lab, the final lensometer check (fail:
remade), dispatch with a tag, and the shop opening the parcel (intact: the
customer is told; damaged on the way: back to head office)."""
from __future__ import annotations

import json

from sqlalchemy import select

from test_counter_workflows import _till_open, _order, _post_order, _stocked_product
from test_head_office import _head_office, _requests, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.models import (LabJob, MaterialReturn, MessageLog, PurchaseOrder, QualityCheck, SalesOrder,
                             SalesOrderLine, ShopNotice, StockRequest, Supplier, Transfer)
from optiflow.services import quality
from optiflow.services import stock_requests as req_svc
from optiflow.services.common import stock_on_hand


def _db():
    return get_sessionmaker("main")()


def _stage(order_id: int) -> str:
    with _db() as db:
        return db.get(SalesOrder, order_id).workflow_stage


def _job(order_id: int) -> LabJob:
    with _db() as db:
        return db.execute(select(LabJob).where(LabJob.order_id == order_id,
                                               LabJob.status != "cancelled")).scalars().one()


def _order_and_buy(sku: str):
    """A shop-1 order for two -2.00/-0.50x90 lenses, bought in by head office."""
    lens = _stocked_product(sku, 2, 0, kind="lens")
    with _db() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", customer_name="Ravi QC", customer_phone="9846012345",
                               lines=json.dumps([{"product_id": lens, "qty": 2, "unit_price": 1200, "rx_eye": "ou",
                                                  "rx_sph": "-2", "rx_cyl": "-0.5", "rx_axis": "90"}])))
    (req,) = _requests(o.id)
    assert ho.post(f"/head-office/requests/{req.id}/order", data={"supplier_id": str(sup)},
                   follow_redirects=False).status_code == 303
    assert _stage(o.id) == "sourcing"
    with _db() as db:
        po_id = db.get(StockRequest, req.id).po_id
    assert ho.post(f"/head-office/po/{po_id}/receive", follow_redirects=False).status_code == 303
    assert _stage(o.id) == "inward_qc"
    return o, req.id, lens, ho


def _ticks(rid: int) -> list[str]:
    with _db() as db:
        return [k for k, _ in quality.inward_checks(db, db.get(StockRequest, rid))]


GOOD = {"od_sph": "-2", "od_cyl": "-0.5", "od_axis": "90", "os_sph": "-2.02", "os_cyl": "-0.5", "os_axis": "88"}
ALL_TICKS = ["edge_polish", "no_scratch", "alignment"]


def _to_fitted(ho, job_id: int) -> None:
    for st in ("surfaced", "edged", "fitted"):
        assert ho.post(f"/lab/jobs/{job_id}/status", data={"status": st},
                       follow_redirects=False).status_code == 303


def test_failed_goods_go_back_to_the_supplier_and_are_ordered_again():
    o, rid, lens, ho = _order_and_buy("QC-IN-FAIL")
    with _db() as db:
        ho_id = req_svc.head_office_shop(db).id
        assert stock_on_hand(db, lens, ho_id) == 2
    page = ho.get("/head-office").text
    assert "Goods check" in page and "Uncut lens power is as ordered" in page
    # failing needs a reason
    assert ho.post(f"/head-office/requests/{rid}/check", data={"result": "fail"}).status_code == 409
    r = ho.post(f"/head-office/requests/{rid}/check", follow_redirects=False, data={
        "result": "fail", "reason": "right lens is -2.50", "return_reason": "wrong_power"})
    assert r.status_code == 303, r.text
    with _db() as db:
        ret = db.execute(select(MaterialReturn).where(MaterialReturn.request_id == rid)).scalars().one()
        assert (ret.shop_id, ret.status, ret.outcome, ret.reason) == (ho_id, "accepted", "supplier", "wrong_power")
        assert stock_on_hand(db, lens, ho_id) == 0        # went back to the supplier
        assert db.get(StockRequest, rid).status == "cancelled"
        new = db.get(StockRequest, ret.replacement_id)
        assert (new.shop_id, new.order_id, new.status) == (1, o.id, "pending")
        assert db.get(SalesOrder, o.id).workflow_stage == "submitted_to_ho"
        qc = db.execute(select(QualityCheck).where(QualityCheck.stock_request_id == rid)).scalars().one()
        assert (qc.stage, qc.passed, qc.failure_reason) == ("inward", False, "right lens is -2.50")
        new_id = new.id
    # the replacement is ordered and arrives: this time it passes and goes to the lab
    with _db() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    assert ho.post(f"/head-office/requests/{new_id}/order", data={"supplier_id": str(sup)},
                   follow_redirects=False).status_code == 303
    with _db() as db:
        po_id = db.get(StockRequest, new_id).po_id
    ho.post(f"/head-office/po/{po_id}/receive")
    # every check must be ticked to pass
    assert ho.post(f"/head-office/requests/{new_id}/check", data={"result": "pass", "tick": ["power"]}).status_code == 409
    assert ho.post(f"/head-office/requests/{new_id}/check", follow_redirects=False,
                   data={"result": "pass", "tick": _ticks(new_id)}).status_code == 303
    assert _stage(o.id) == "sent_to_lab"
    job = _job(o.id)
    assert job.lab_shop_id == ho_id and job.status == "ordered"
    # it goes to the shop with the glasses, not on its own
    assert ho.post(f"/head-office/requests/{new_id}/dispatch").status_code == 409


@_till_open(1)
def test_glasses_out_of_tolerance_are_remade_then_dispatched_and_received():
    o, rid, lens, ho = _order_and_buy("QC-OUT")
    assert ho.post(f"/head-office/requests/{rid}/check", follow_redirects=False,
                   data={"result": "pass", "tick": _ticks(rid)}).status_code == 303
    job = _job(o.id)
    assert "Head office lab" in ho.get("/head-office").text or job.lab_name == "Head office lab"
    with _shop_user(1) as shop:
        # the shop cannot work on or finish a head office job
        assert shop.post(f"/lab/jobs/{job.id}/status", data={"status": "ready"}).status_code == 403
    # ready only through the final check
    assert ho.post(f"/lab/jobs/{job.id}/status", data={"status": "ready"}).status_code == 409
    _to_fitted(ho, job.id)
    assert _stage(o.id) == "outward_qc"
    page = ho.get("/head-office").text
    assert "Final check" in page and "-2.00" in page

    # out of tolerance cannot pass
    bad = {**GOOD, "od_sph": "-2.25"}
    r = ho.post(f"/lab/jobs/{job.id}/check", data={"result": "pass", "tick": ALL_TICKS, **bad})
    assert r.status_code == 409 and "Right SPH" in r.text
    # it fails: back to the lab for new lenses, spoilt ones written off and ordered again
    r = ho.post(f"/lab/jobs/{job.id}/check", follow_redirects=False,
                data={"result": "fail", "remake": "lenses", "wasted": "1", "tick": ALL_TICKS, **bad})
    assert r.status_code == 303, r.text
    with _db() as db:
        j = db.get(LabJob, job.id)
        assert (j.status, j.remake_count) == ("ordered", 1)
        qc = db.execute(select(QualityCheck).where(QualityCheck.lab_job_id == job.id)).scalars().one()
        assert not qc.passed and "Right SPH -2.25, ordered -2.00" in qc.failure_reason
        ho_id = req_svc.head_office_shop(db).id
        assert stock_on_hand(db, lens, ho_id) == 0           # written off
        again = [r for r in req_svc.for_order(db, o.id) if r.status == "pending"]
        assert again and again[0].note.startswith("New lenses")
        again_id = again[0].id
    assert _stage(o.id) == "submitted_to_ho"
    # the new lenses come in and pass; the job carries on
    with _db() as db:
        sup = db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id
    ho.post(f"/head-office/requests/{again_id}/order", data={"supplier_id": str(sup)})
    with _db() as db:
        po_id = db.get(StockRequest, again_id).po_id
    ho.post(f"/head-office/po/{po_id}/receive")
    ho.post(f"/head-office/requests/{again_id}/check", data={"result": "pass", "tick": _ticks(again_id)})
    assert _stage(o.id) == "sent_to_lab"
    _to_fitted(ho, job.id)
    r = ho.post(f"/lab/jobs/{job.id}/check", follow_redirects=False,
                data={"result": "pass", "tick": ALL_TICKS, "pd": "", **GOOD})
    assert r.status_code == 303, r.text
    assert _stage(o.id) == "in_transit_to_branch"
    with _db() as db:
        tr = db.execute(select(Transfer).where(Transfer.order_id == o.id)).scalars().one()
        assert (tr.from_shop, tr.to_shop, tr.status) == (ho_id, 1, "in_transit")
    tag = ho.get(f"/head-office/orders/{o.id}/tag")
    assert tag.status_code == 200 and o.number in tag.text and "<svg" in tag.text

    with _shop_user(1) as shop:
        page = shop.get(f"/orders/{o.id}").text
        assert "Parcel from head office" in page and "Final check after the lab" in page
        r = shop.post(f"/orders/{o.id}/parcel", data={"result": "intact"}, follow_redirects=False)
        assert r.status_code == 303, r.text
        with _db() as db:
            assert stock_on_hand(db, lens, 1) == 2
            assert db.get(LabJob, job.id).status == "ready"
            assert db.get(SalesOrder, o.id).workflow_stage == "ready_for_pickup"
            msg = db.execute(select(MessageLog).where(MessageLog.template_code == "order_ready")
                             .order_by(MessageLog.id.desc())).scalars().first()
            assert msg.status == "queued" and o.number in msg.body
        page = shop.get(f"/orders/{o.id}").text
        assert "https://wa.me/919846012345" in page
        # the customer collects
        shop.post(f"/orders/{o.id}/collect", data={"amount": "2400", "method": "cash"})
        with _db() as db:
            line = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalars().one()
        assert shop.post(f"/orders/{o.id}/deliver", data={f"deliver_{line.id}": "2"},
                         follow_redirects=False).status_code == 303
        assert _stage(o.id) == "delivered"


def test_parcel_damaged_on_the_way_goes_back_to_head_office():
    o, rid, lens, ho = _order_and_buy("QC-TRANSIT")
    ho.post(f"/head-office/requests/{rid}/check", data={"result": "pass", "tick": _ticks(rid)})
    job = _job(o.id)
    _to_fitted(ho, job.id)
    assert ho.post(f"/lab/jobs/{job.id}/check", follow_redirects=False,
                   data={"result": "pass", "tick": ALL_TICKS, **GOOD}).status_code == 303
    with _db() as db:
        ho_id = req_svc.head_office_shop(db).id
    with _shop_user(1) as shop:
        assert shop.post(f"/orders/{o.id}/parcel", data={"result": "damaged"}).status_code == 409   # say what
        r = shop.post(f"/orders/{o.id}/parcel", follow_redirects=False,
                      data={"result": "damaged", "reason": "left lens cracked"})
        assert r.status_code == 303, r.text
    with _db() as db:
        tr = db.execute(select(Transfer).where(Transfer.order_id == o.id)).scalars().one()
        assert tr.status == "cancelled"
        assert stock_on_hand(db, lens, 1) == 0 and stock_on_hand(db, lens, ho_id) == 2
        j = db.get(LabJob, job.id)
        assert (j.status, j.remake_count) == ("fitted", 1)
        assert db.get(SalesOrder, o.id).workflow_stage == "outward_qc"
        assert db.get(StockRequest, rid).status == "at_ho"
        qc = db.execute(select(QualityCheck).where(QualityCheck.stage == "branch_transit",
                                                   QualityCheck.order_id == o.id)).scalars().one()
        assert not qc.passed and qc.failure_reason == "left lens cracked"
        assert db.execute(select(ShopNotice).where(ShopNotice.shop_id == ho_id,
                                                   ShopNotice.kind == "transit_damage")).first()
    # the shop sends the glasses back with a tracking code; they cannot pass until they arrive
    from optiflow.models import ParcelProblem
    from optiflow.services import supply
    with _db() as db:
        back = supply.return_pending(db, o.id)
        pp = db.execute(select(ParcelProblem).where(ParcelProblem.order_id == o.id)).scalars().one()
        assert back is not None and back.status == "packed" and pp.kind == "damaged" and pp.status == "open"
    assert back.code in ho.get("/head-office").text
    with _shop_user(1) as shop:
        assert back.code in shop.get(f"/orders/{o.id}").text
        assert shop.post(f"/orders/{o.id}/return-parcel", follow_redirects=False,
                         data={"courier": "DTDC", "courier_ref": "R-1"}).status_code == 303
    r = ho.post(f"/lab/jobs/{job.id}/check", data={"result": "pass", "tick": ALL_TICKS, **GOOD})
    assert r.status_code == 409 and "way back" in r.text
    assert ho.post(f"/head-office/shipments/{back.id}/arrived", follow_redirects=False).status_code == 303
    # fixed, checked again and sent again; this time it arrives intact
    assert ho.post(f"/lab/jobs/{job.id}/check", follow_redirects=False,
                   data={"result": "pass", "tick": ALL_TICKS, **GOOD}).status_code == 303
    with _shop_user(1) as shop:
        assert shop.post(f"/orders/{o.id}/parcel", data={"result": "intact"},
                         follow_redirects=False).status_code == 303
    assert _stage(o.id) == "ready_for_pickup"


def test_a_shops_own_lab_does_its_own_final_check():
    lens = _stocked_product("QC-SHOPLAB", 1, 2, kind="lens")
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lab_job="1", customer_name="Shop Lab", customer_phone="9846099999",
                               lines=json.dumps([{"product_id": lens, "qty": 2, "unit_price": 900, "rx_eye": "ou",
                                                  "rx_sph": "-2", "rx_cyl": "-0.5", "rx_axis": "90"}])))
        job = _job(o.id)
        assert job.lab_shop_id is None
        _to_fitted(shop, job.id)
        assert "Final check" in shop.get("/lab/jobs").text
        assert shop.post(f"/lab/jobs/{job.id}/check", follow_redirects=False,
                         data={"result": "pass", "tick": ALL_TICKS, **GOOD}).status_code == 303
        with _db() as db:
            assert db.get(LabJob, job.id).status == "ready"
            assert db.get(SalesOrder, o.id).workflow_stage == "ready_for_pickup"
            assert not db.execute(select(Transfer).where(Transfer.order_id == o.id)).first()


def test_tolerances():
    want = {"od": {"sph": -2.0, "cyl": -0.5, "axis": 90, "add": None},
            "os": {"sph": 1.0, "cyl": None, "axis": None, "add": None}, "pd": 62}
    ok = {"od": {"sph": -2.12, "cyl": -0.5, "axis": 98, "add": None},
          "os": {"sph": 1.12, "cyl": None, "axis": None, "add": None}, "pd": 63.5}
    assert quality.variances(want, ok) == []
    bad = {"od": {"sph": -2.0, "cyl": -0.5, "axis": 100, "add": None},
           "os": {"sph": 1.25, "cyl": None, "axis": None, "add": None}, "pd": 65}
    out = quality.variances(want, bad)
    assert any("Right AXIS" in b for b in out) and any("Left SPH" in b for b in out) and any("PD" in b for b in out)
    assert quality.axis_tolerance(0.25) > quality.axis_tolerance(2.0)


def test_receiving_the_request_is_the_same_as_an_intact_parcel():
    o, rid, lens, ho = _order_and_buy("QC-REQRCV")
    ho.post(f"/head-office/requests/{rid}/check", data={"result": "pass", "tick": _ticks(rid)})
    job = _job(o.id)
    _to_fitted(ho, job.id)
    ho.post(f"/lab/jobs/{job.id}/check", data={"result": "pass", "tick": ALL_TICKS, **GOOD})
    with _shop_user(1) as shop:
        assert shop.post(f"/stock-requests/{rid}/receive", follow_redirects=False).status_code == 303
    assert _stage(o.id) == "ready_for_pickup"
    with _db() as db:
        assert db.get(LabJob, job.id).status == "ready"
        assert stock_on_hand(db, lens, 1) == 2
