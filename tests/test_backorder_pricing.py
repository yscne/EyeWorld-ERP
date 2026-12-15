"""Discounts before GST, back orders as head-office draft POs with shop notices,
sales order editing, branch details and the 80 mm receipt."""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import select

from test_counter_workflows import _till_open, _admin, _order, _post_order, _sale, _sell, _stocked_product
from test_head_office import _head_office, _requests, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.models import (Brand, POLine, Product, PurchaseOrder, SalesOrder, SalesOrderLine, Shop,
                             ShopNotice, StockRequest, Supplier)
from optiflow.services import pricing
from optiflow.services import stock_requests as req_svc


def _supplier() -> int:
    with get_sessionmaker("main")() as db:
        return db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id


def _lens(sku: str, shop_id: int, qty: float, tax: float = 0.05) -> int:
    pid = _stocked_product(sku, shop_id, qty, kind="lens")
    with get_sessionmaker("main")() as db:
        db.get(Product, pid).tax_rate = tax
        db.commit()
    return pid


def _draft(order_id: int) -> PurchaseOrder | None:
    with get_sessionmaker("main")() as db:
        return db.execute(select(PurchaseOrder).where(
            PurchaseOrder.sales_order_id == order_id).order_by(PurchaseOrder.id.desc())).scalars().first()


# ------------------------------------------------------------------ pricing
def test_discount_comes_off_before_gst():
    disc = pricing.line_discount(1, 7000, 10, None)
    assert disc == 700
    a = pricing.amounts(1, 7000, disc, 0.05, True)                 # the MRP includes GST
    assert (a["net"], a["tax"], a["total"]) == (6000, 300, 6300)
    a = pricing.amounts(1, 7000, disc, 0.05, False)                # saved before that rule: on top
    assert (a["net"], a["tax"], a["total"]) == (6300, 315, 6615)
    assert pricing.line_discount(1, 100, 0, 250) == 100              # never more than the line
    shares = pricing.spread_bill_discount([599, 6300, 0], 100)
    assert sum(shares) == 100 and shares[2] == 0 and shares[1] > shares[0]


def test_sales_order_line_percent_discount_lowers_the_tax():
    client = _admin()
    pid = _lens("BO-PCT", 1, 5)
    o = _order(_post_order(client, shop_id="1", lines=json.dumps([
        {"product_id": pid, "qty": 1, "unit_price": 7000, "disc_pct": 10, "rx_pd": "63"}])))
    with get_sessionmaker("main")() as db:
        order = db.get(SalesOrder, o.id)
        (ln,) = db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == o.id)).scalars()
        assert (ln.discount, ln.disc_pct, ln.rx_pd) == (700, 10, "63")
        assert (order.subtotal, order.tax, order.total) == (6000, 300, 6300)   # GST is inside the MRP


def test_pos_bill_discount_lowers_the_gst_and_receipt_matches():
    client = _admin()
    pid = _lens("BO-POS", 1, 5, tax=0.05)
    sale = _sale(_sell(client, pid, qty=2, discount=20))
    with get_sessionmaker("main")() as db:
        from optiflow.models import Sale
        s = db.get(Sale, sale.id)
        assert (s.subtotal, s.tax, s.total) == (171.43, 8.57, 180)   # the GST inside 180, not 200
        order = db.get(SalesOrder, s.order_id)
        assert order.total == s.total and order.tax == s.tax
    text = re.sub(r"<[^>]+>", " ", client.get(f"/pos/receipt/{sale.id}").text)
    assert re.search(r"Taxable value\s+171\.43", text) and re.search(r"CGST\s+4\.2[89]", text)
    assert "Only Only" not in text and "Rupees One Hundred" not in text.split("Rupees", 1)[0]


@_till_open(1)
def test_full_refund_of_a_discounted_sale_returns_what_was_paid():
    client = _admin()
    pid = _lens("BO-REF", 1, 5, tax=0.05)
    sale = _sale(_sell(client, pid, qty=2, discount=20))
    assert client.post(f"/pos/refund/{sale.id}", follow_redirects=False).status_code == 303
    with get_sessionmaker("main")() as db:
        from optiflow.models import Sale
        ref = db.execute(select(Sale).where(Sale.ref_sale_id == sale.id)).scalar_one()
        assert ref.total == db.get(Sale, sale.id).total == 180


# -------------------------------------------------------------- back orders
def test_back_order_becomes_a_draft_po_that_head_office_sends():
    pid = _lens("BO-SHORT", 2, 0)          # none in shop 1
    sup = _supplier()
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 2, "unit_price": 500}])))
        (req,) = _requests(o.id)
        draft = _draft(o.id)
        with get_sessionmaker("main")() as db:
            ho_id = req_svc.head_office_shop(db).id
        # head office buys into its own warehouse
        assert draft and (draft.status, draft.supplier_id, draft.shop_id) == ("draft", 0, ho_id)
        assert req.po_id == draft.id
        # a draft cannot be received
        assert shop.post(f"/stock-requests/{req.id}/receive", follow_redirects=False).status_code == 409
        assert "Draft purchase order" in ho.get("/head-office").text
        assert ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False,
                       data={"supplier_id": ""}).status_code == 409   # supplier needed
        r = ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False, data={
            "supplier_id": str(sup), "expected": "2026-12-24", "tracking": "DTDC123"})
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            pos = db.execute(select(PurchaseOrder).where(PurchaseOrder.sales_order_id == o.id)).scalars().all()
            assert len(pos) == 1                       # the draft became the PO, no second one
            po = pos[0]
            assert (po.status, po.supplier_id, po.tracking_no) == ("submitted", sup, "DTDC123")
            assert po.expected_date == datetime(2026, 12, 24) and po.sent_at
            (n,) = db.execute(select(ShopNotice).where(ShopNotice.shop_id == 1,
                                                       ShopNotice.link == f"/orders/{o.id}")).scalars()
            assert "DTDC123" in n.body and "24/12/2026" in n.body
        # the shop sees it on its dashboard and on the order
        assert "DTDC123" in shop.get("/dashboard").text
        assert "DTDC123" in shop.get(f"/orders/{o.id}").text
        # head office updates the tracking later: a fresh notice
        assert ho.post(f"/head-office/po/{po.id}/tracking", follow_redirects=False,
                       data={"expected": "2026-12-27", "tracking": "DTDC999"}).status_code == 303
        with get_sessionmaker("main")() as db:
            assert db.get(PurchaseOrder, po.id).tracking_no == "DTDC999"
            assert db.execute(select(ShopNotice).where(ShopNotice.body.contains("DTDC999"))).first()
            nid = db.execute(select(ShopNotice.id).where(ShopNotice.shop_id == 1)
                             .order_by(ShopNotice.id.desc())).scalar()
        assert shop.post(f"/notices/{nid}/read", follow_redirects=False).status_code == 303
        with get_sessionmaker("main")() as db:
            assert db.get(ShopNotice, nid).read_at


def test_line_marked_to_order_goes_to_head_office_even_with_stock():
    pid = _lens("BO-FORCE", 1, 10)
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 900, "force_order": True}])))
    (req,) = _requests(o.id)
    assert _draft(o.id).status == "draft"


def test_sending_from_another_shop_cancels_the_draft():
    pid = _lens("BO-SEND", 2, 5)           # shop 2 has it, shop 1 not
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 500}])))
    (req,) = _requests(o.id)
    assert ho.post(f"/head-office/requests/{req.id}/send", data={"from_shop": "2"},
                   follow_redirects=False).status_code == 303
    assert _draft(o.id).status == "cancelled"


def test_edit_order_until_head_office_acts():
    pid = _lens("BO-EDIT", 2, 0)
    sup = _supplier()
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 500}])))
        assert "Save changes" in shop.get(f"/orders/{o.id}/edit").text
        r = shop.post(f"/orders/{o.id}/edit", follow_redirects=False, data={
            "shop_id": "1", "lines": json.dumps([
                {"product_id": pid, "qty": 3, "unit_price": 500, "discount": 150}])})
        assert r.status_code == 303, r.text
        with get_sessionmaker("main")() as db:
            order = db.get(SalesOrder, o.id)
            assert (order.subtotal, order.total) == (1285.71, 1350)
            reqs = {q.status for q in db.execute(select(StockRequest).where(
                StockRequest.order_id == o.id)).scalars()}
            assert reqs == {"cancelled", "pending"}
            drafts = db.execute(select(PurchaseOrder).where(
                PurchaseOrder.sales_order_id == o.id, PurchaseOrder.status == "draft")).scalars().all()
            assert len(drafts) == 1
            assert sum(pl.qty for pl in db.execute(select(POLine).where(
                POLine.po_id == drafts[0].id)).scalars()) == 3
        (req,) = [q for q in _requests(o.id) if q.status == "pending"]
        assert ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False,
                       data={"supplier_id": str(sup)}).status_code == 303
        # the PO is sent: no more editing
        assert shop.get(f"/orders/{o.id}/edit").status_code == 409


# ---------------------------------------------------------- shop + receipt
def test_shop_details_print_on_the_receipt_without_status_badge():
    client = _admin()
    with get_sessionmaker("main")() as db:
        shop = db.get(Shop, 1)
        old = (shop.name, shop.address, shop.phone, shop.gstin)
    try:
        assert client.post("/shops/1/edit", follow_redirects=False, data={
            "name": "Perinthalmanna", "address": "Calicut Road, Perinthalmanna 679322",
            "phone": "9847000000", "gstin": "32ABCDE1234F1Z5", "state": "Kerala"}).status_code == 303
        assert client.post("/shops/1/edit", data={"name": "X", "gstin": "short"}).status_code == 400
        pid = _lens("BO-RCPT", 1, 3)
        sale = _sale(_sell(client, pid))
        page = client.get(f"/pos/receipt/{sale.id}").text
        for bit in ("Perinthalmanna", "Calicut Road", "Ph: 9847000000", "GSTIN: 32ABCDE1234F1Z5",
                    "rcpt-logo", "size: auto; margin: 0"):
            assert bit in page, bit
        assert ">completed<" not in page
    finally:
        with get_sessionmaker("main")() as db:
            shop = db.get(Shop, 1)
            shop.name, shop.address, shop.phone, shop.gstin = old
            db.commit()


def test_receipt_and_invoice_print_brand_before_a_model_code_name():
    client = _admin()
    pid = _lens("BO-BRAND", 1, 3)
    with get_sessionmaker("main")() as db:
        brand = Brand(name="RCPTBRAND")
        db.add(brand)
        db.flush()
        p = db.get(Product, pid)
        p.name, p.brand_id = "0OX 8052 0457", brand.id
        db.commit()
    sale = _sale(_sell(client, pid))
    for url in (f"/pos/receipt/{sale.id}", f"/pos/invoice/{sale.id}"):
        assert "RCPTBRAND 0OX 8052 0457" in client.get(url).text, url


def test_line_marked_to_order_is_not_asked_for_again_once_its_goods_arrive():
    pid = _lens("BO-FORCE-RCV", 1, 10)
    sup = _supplier()
    ho = _head_office()
    with _shop_user(1) as shop:
        o = _order(_post_order(shop, shop_id="1", lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 900, "force_order": True}])))
        (req,) = _requests(o.id)
        assert ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False,
                       data={"supplier_id": str(sup)}).status_code == 303
        # the goods come to head office first, not to the shop
        assert shop.post(f"/stock-requests/{req.id}/receive", follow_redirects=False).status_code == 409
        from ho_helpers import through_ho
        with get_sessionmaker("main")() as db:
            through_ho(db, db.get(StockRequest, req.id))
            db.commit()
        # goods are in: nothing more to ask head office for
        assert shop.post(f"/orders/{o.id}/request-stock", follow_redirects=False).status_code == 409
        assert "Ask head office for what this shop is short of" not in shop.get(f"/orders/{o.id}").text
