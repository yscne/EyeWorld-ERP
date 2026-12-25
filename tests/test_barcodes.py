"""7-digit barcodes: one item number per product, the same in every shop, and
custom lens codes (shop number + 5 digits) made when the sales order is saved."""
from __future__ import annotations

import json

from sqlalchemy import select, update

from test_counter_workflows import _admin, _order, _post_order, _stocked_product, app  # noqa: F401
from test_head_office import _head_office, _requests, _shop_user

from optiflow.db import get_sessionmaker
from optiflow.models import (LensCode, POLine, Product, PurchaseOrder, SalesOrderLine, Shop,
                             StockRequest, StockRequestLine, Supplier, SyncState)
from optiflow.services import barcodes
from optiflow.services import purchasing
from optiflow.services import stock_requests as req_svc


def _db():
    return get_sessionmaker("main")()


def _shop(no: str) -> Shop:
    with _db() as db:
        return db.execute(select(Shop).where(Shop.barcode_no == no)).scalars().one()


def _item(pid: int) -> str:
    with _db() as db:
        return db.get(Product, pid).item_no


def _supplier() -> int:
    with _db() as db:
        return db.execute(select(Supplier).order_by(Supplier.id)).scalars().first().id


def _lens_order(shop_id: int, pid: int, extra=()):
    """A sales order with a right and a left custom lens (plus extra lines)."""
    with _shop_user(shop_id) as shop:
        return _order(_post_order(shop, shop_id=str(shop_id), lines=json.dumps([
            {"product_id": pid, "qty": 1, "unit_price": 900, "rx_eye": "od", "rx_sph": "1.5"},
            {"product_id": pid, "qty": 1, "unit_price": 900, "rx_eye": "os", "rx_sph": "1.75"},
            *extra])))


def _codes(order_id: int, status: str | None = "active") -> list[LensCode]:
    with _db() as db:
        q = select(LensCode).where(LensCode.order_id == order_id).order_by(LensCode.id)
        if status:
            q = q.where(LensCode.status == status)
        return list(db.execute(q).scalars())


def _own_computer(shop_id: int, on: bool) -> None:
    with _db() as db:
        db.get(Shop, shop_id).own_computer = on
        db.commit()


# ------------------------------------------------------------------ numbers
def test_shops_are_numbered_by_their_code_and_head_office_is_00():
    with _db() as db:
        nos = {s.code: s.barcode_no for s in db.execute(select(Shop)).scalars()}
        assert nos["SH01"] == "01" and nos["SH02"] == "02" and nos["SH03"] == "03"
        assert req_svc.head_office_shop(db).barcode_no == "00"
        assert len(set(nos.values())) == len(nos) and all(len(n) == 2 for n in nos.values())
    from optiflow.services.shops import ensure_shop
    with _db() as db:
        new = ensure_shop(db, name="Barcode Town")
        assert new.barcode_no not in set(nos.values()) and new.barcode_no.isdigit()


def test_every_new_product_gets_the_next_7_digit_number():
    a = _stocked_product("BC-NUM-A", 1, 0)
    b = _stocked_product("BC-NUM-B", 1, 0)
    assert len(_item(a)) == 7 and int(_item(a)) >= barcodes.ITEM_FIRST
    assert int(_item(b)) == int(_item(a)) + 1


def test_numbers_continue_after_the_highest_code_in_use():
    with _db() as db:
        top = max(int(n) for n in db.execute(select(Product.item_no)).scalars() if barcodes.is_item_code(n))
        high = str(max(top, 1102175) + 1)
        db.add(Product(sku="BC-HIGH", name="Imported frame", price=100, item_no=high))
        db.commit()
    assert _item(_stocked_product("BC-AFTER-HIGH", 1, 0)) == str(int(high) + 1)


def test_a_special_orders_own_product_takes_no_number():
    with _db() as db:
        p = Product(sku="SO-0123456789", name="Custom lens", price=0, kind="lens", active=False)
        db.add(p)
        db.commit()
        assert p.item_no == ""


def test_old_seven_digit_codes_become_item_numbers_once():
    with _db() as db:
        old = Product(sku="1345678", barcode="1345678", name="Old frame", price=100)
        sku_only = Product(sku="1345679", barcode="", name="Old lens case", price=10)
        boxed = Product(sku="BC-BOXED", barcode="8901234567893", name="Boxed solution", price=10)
        db.add_all([old, sku_only, boxed])
        db.commit()
        ids = old.id, sku_only.id, boxed.id
        # as they were before every product had an item number
        db.execute(update(Product).where(Product.id.in_(ids)).values(item_no=""))
        db.execute(update(Shop).where(Shop.code == "SH02").values(barcode_no=""))
        db.query(SyncState).filter(SyncState.key == barcodes.BACKFILL_KEY).delete()
        db.commit()
        assert barcodes.backfill(db)
        db.commit()
        old, sku_only, boxed = (db.get(Product, i) for i in ids)
        assert (old.item_no, old.barcode, old.sku) == ("1345678", "", "1345678")
        assert sku_only.item_no == "1345679"
        assert len(boxed.item_no) == 7 and boxed.barcode == "8901234567893"
        assert db.execute(select(Shop).where(Shop.code == "SH02")).scalars().one().barcode_no == "02"
        assert not barcodes.backfill(db)
        assert barcodes.resolve(db, "1345678").product.id == ids[0]


def test_the_item_number_the_old_code_or_the_makers_code_finds_the_product():
    pid = _stocked_product("BC-FIND", 1, 2)
    with _db() as db:
        p = db.get(Product, pid)
        p.barcode = "4006381333931"
        db.commit()
        item = p.item_no
        assert barcodes.resolve(db, item).product.id == pid
        assert barcodes.resolve(db, "4006381333931").product.id == pid
        assert barcodes.resolve(db, "03" + item) is None          # the old 8-digit form is gone
        assert barcodes.resolve(db, "") is None
        assert barcodes.code_for(db.get(Shop, 1), p) == barcodes.code_for(db.get(Shop, 3), p) == item
        # a Perinthalmanna tag from the old software: 6 digits, kept as the second code
        p.barcode = "101417"
        db.commit()
        assert barcodes.resolve(db, "101417").product.id == pid


def test_till_search_shows_the_item_number():
    client = _admin()
    pid = _stocked_product("BC-TILL", 1, 3)
    item = _item(pid)
    hits = client.get("/api/products/search", params={"q": item, "shop_id": 1}).json()
    assert [h["id"] for h in hits] == [pid] and hits[0]["barcode"] == item


def test_product_form_numbers_the_product_and_its_sku():
    client = _admin()
    r = client.post("/products", follow_redirects=False, data={
        "name": "Form frame", "kind": "frame", "price": "100", "cost": "40", "tax_rate": "0.18"})
    assert r.status_code == 303, r.text
    with _db() as db:
        p = db.execute(select(Product).where(Product.name == "Form frame")).scalars().one()
        assert p.sku == p.item_no and len(p.item_no) == 7
    # a second code cannot be another product's barcode, nor look like a lens code
    other = _stocked_product("BC-OTHER", 1, 0)
    assert client.post(f"/inventory/barcodes/{p.id}", data={"barcode": _item(other)}).status_code == 409
    assert client.post(f"/inventory/barcodes/{p.id}", data={"barcode": "0200001"}).status_code == 409
    assert client.post(f"/inventory/barcodes/{p.id}", data={"barcode": "8906000000013"},
                       follow_redirects=False).status_code == 303
    assert "8906000000013" in client.get("/inventory/barcodes").text


# ----------------------------------------------------------- custom lenses
def test_each_custom_lens_gets_its_shops_code_when_the_order_is_saved():
    lens = _stocked_product("BC-RX-LENS", 1, 0, kind="lens")
    cl = _stocked_product("BC-CONTACT", 1, 0, kind="contact_lens")
    o = _lens_order(2, lens, extra=[{"product_id": cl, "qty": 1, "unit_price": 500, "rx_eye": "od",
                                     "rx_sph": "-1.0", "force_order": True}])
    codes = _codes(o.id)
    # one per lens, right and left; the boxed contact lens keeps its own barcode
    assert len(codes) == 2 and all(c.code.startswith("02") and len(c.code) == 7 for c in codes)
    assert all(c.code == f"02{c.seq:05d}" and c.seq < barcodes.LENS_MAIN_FIRST for c in codes)
    with _db() as db:
        so_lines = {l.id: l for l in db.execute(select(SalesOrderLine).where(
            SalesOrderLine.order_id == o.id)).scalars()}
    assert sorted(so_lines[c.so_line_id].rx_eye for c in codes) == ["od", "os"]
    # the bill shows each lens's code, and the contact lens its item number
    assert {so_lines[c.so_line_id].barcode for c in codes} == {c.code for c in codes}
    assert next(l for l in so_lines.values() if l.product_id == cl).barcode == _item(cl)
    # the back-order PO head office gets carries the same codes
    (req,) = _requests(o.id)
    with _db() as db:
        po = db.get(PurchaseOrder, db.get(StockRequest, req.id).po_id)
        on_po = barcodes.lens_codes_of(db, po_id=po.id)
        assert sorted(c.code for cs in on_po.values() for c in cs) == sorted(c.code for c in codes)
        for pl_id, cs in on_po.items():
            assert json.loads(db.get(POLine, pl_id).details)["barcode"] == ", ".join(c.code for c in cs)
    # a lens bought for plain stock has none
    with _db() as db:
        po = purchasing.create_po(db, shop_id=1, supplier_id=_supplier(), user_id=1,
                                  lines=[{"product_id": lens, "qty": 4, "unit_cost": 50}])
        db.commit()
        assert not barcodes.lens_codes_of(db, po_id=po.id)


def test_editing_an_order_keeps_its_lens_codes_and_cancelling_drops_them():
    lens = _stocked_product("BC-RX-EDIT", 1, 0, kind="lens")
    o = _lens_order(1, lens)
    before = sorted(c.code for c in _codes(o.id))
    with _shop_user(1) as shop:
        # the left lens comes off; the right one stays
        r = shop.post(f"/orders/{o.id}/edit", follow_redirects=False, data={"lines": json.dumps([
            {"product_id": lens, "qty": 1, "unit_price": 900, "rx_eye": "od", "rx_sph": "1.5"}])})
        assert r.status_code == 303, r.text
    kept = _codes(o.id)
    assert len(kept) == 1 and kept[0].code in before
    assert [c.code for c in _codes(o.id, status="cancelled")] == [c for c in before if c != kept[0].code]
    with _shop_user(1) as shop:
        assert shop.post(f"/orders/{o.id}/cancel", follow_redirects=False).status_code == 303
    assert not _codes(o.id)


def test_buying_requests_together_keeps_the_codes_and_a_remake_gets_new_ones():
    lens = _stocked_product("BC-RX-TOGETHER", 1, 0, kind="lens")
    o1, o2 = _lens_order(1, lens), _lens_order(3, lens)
    before = {c.id: c.code for c in _codes(o1.id) + _codes(o2.id)}
    assert len(before) == 4
    (r1,), (r2,) = _requests(o1.id), _requests(o2.id)
    with _db() as db:
        po = req_svc.order_together(db, [db.get(StockRequest, r1.id), db.get(StockRequest, r2.id)],
                                    supplier_id=_supplier(), user_id=1)
        db.commit()
        on_po = barcodes.lens_codes_of(db, po_id=po.id)
    after = {c.id: c.code for c in _codes(o1.id) + _codes(o2.id)}
    assert after == before                                     # same lenses, same codes
    assert sorted(c.id for cs in on_po.values() for c in cs) == sorted(before)
    assert {c.code[:2] for c in _codes(o1.id)} == {"01"} and {c.code[:2] for c in _codes(o2.id)} == {"03"}

    # the right lens is spoilt in the lab and asked for again: a new lens, a new code
    right = next(c for c in _codes(o1.id) if c.unit == 1)
    with _db() as db:
        so_line = db.get(SalesOrderLine, right.so_line_id)
        req = req_svc.create_request(db, shop_id=1, lines=[{"product_id": lens, "qty": 1,
                                                            "so_line_id": so_line.id}],
                                     user_id=1, order_id=o1.id, note="New lenses: remake")
        req_svc.draft_po(db, req, 1)
        db.commit()
    old = next(c for c in _codes(o1.id, status=None) if c.id == right.id)
    new = [c for c in _codes(o1.id) if c.so_line_id == right.so_line_id]
    assert old.status == "replaced" and len(new) == 1 and new[0].code != right.code
    assert old.replaced_by_id == new[0].id and new[0].code.startswith("01")


def test_a_refused_request_cancels_its_lens_codes():
    lens = _stocked_product("BC-RX-REFUSED", 1, 0, kind="lens")
    o = _lens_order(1, lens)
    (req,) = _requests(o.id)
    with _db() as db:
        req_svc.reject(db, db.get(StockRequest, req.id), user_id=1, reply="Lens discontinued")
        db.commit()
    assert not _codes(o.id) and {c.status for c in _codes(o.id, status=None)} == {"cancelled"}


def test_scanning_a_lens_code_opens_its_order_and_its_labels_print():
    lens = _stocked_product("BC-RX-SCAN", 1, 0, kind="lens")
    o = _lens_order(1, lens)
    code = _codes(o.id)[0].code
    client = _admin()
    r = client.get("/search", params={"q": code}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/orders/{o.id}")
    page = client.get(f"/orders/{o.id}").text
    assert f'id="lens-{code}"' in page and f"/inventory/labels/lens?order={o.id}" in page
    sheet = client.get("/inventory/labels/lens", params={"order": o.id}).text       # a page to print from, not a print
    assert code in sheet and o.number in sheet and "window.print()" not in sheet
    preview = client.get("/inventory/labels/lens", params={"order": o.id, "out": "preview"})
    assert "class='tag now'" in preview.text and "window.print()" not in preview.text
    printed = client.get("/inventory/labels/lens", params={"order": o.id, "out": "print"})
    assert printed.headers["content-type"] == "application/pdf"
    assert printed.content.startswith(b"%PDF-") and printed.content.count(b"/MediaBox") == len(_codes(o.id))
    job = client.get("/inventory/labels/lens", params={"order": o.id, "out": "tags", "dpi": "300"}).json()
    assert job["dpi"] == 300 and len(job["tags"]) == len(_codes(o.id))
    some = client.get("/inventory/labels/lens", params={"order": o.id, "out": "tags", "only": str(_codes(o.id)[0].id)}).json()
    assert len(some["tags"]) == 1 and some["tags"][0] in client.get(
        "/inventory/labels/lens", params={"order": o.id, "out": "tags"}).json()["tags"]
    with _db() as db:
        po_id = db.execute(select(POLine.po_id).join(LensCode, LensCode.po_line_id == POLine.id)
                           .where(LensCode.code == code)).scalar()
    assert code in client.get(f"/purchasing/{po_id}").text
    page = client.get("/inventory/labels/lens", params={"po": po_id}).text
    assert code in page and f'href="/purchasing/{po_id}"' in page


def test_receiving_at_head_office_offers_the_lens_labels():
    lens = _stocked_product("BC-RX-RECEIVE", 1, 0, kind="lens")
    o = _lens_order(1, lens)
    (req,) = _requests(o.id)
    ho = _head_office()
    with _db() as db:
        lines = db.execute(select(StockRequestLine).where(StockRequestLine.request_id == req.id)).scalars().all()
    assert ho.post(f"/head-office/requests/{req.id}/order", follow_redirects=False, data={
        "supplier_id": str(_supplier()), **{f"cost_{ln.id}": "55" for ln in lines}}).status_code == 303
    with _db() as db:
        po = db.get(PurchaseOrder, db.get(StockRequest, req.id).po_id)
    r = ho.post(f"/head-office/po/{po.id}/receive", follow_redirects=False)
    assert r.status_code == 303 and f"received_po={po.id}" in r.headers["location"]
    page = ho.get(r.headers["location"]).text
    assert f"/inventory/labels/lens?po={po.id}" in page and "source=grn" in page


def test_labels_carry_the_item_number():
    client = _admin()
    pid = _stocked_product("BC-LABEL", 3, 2)
    item = _item(pid)
    shop3 = _shop("03")
    sheet = client.post("/inventory/labels/sheets", data={
        "shop_id": str(shop3.id), "items": json.dumps([{"id": pid, "copies": 1}]), "preview": "1"}).text
    assert item in sheet and "03" + item not in sheet
    page = client.get("/inventory/labels", params={"shop": shop3.id}).text
    assert item in page


def test_each_computer_numbers_lenses_from_its_own_block(monkeypatch):
    """The shop's own computer counts from 00001; the main computer, numbering
    for a shop that has its own computer, from 90000: never the same code."""
    from optiflow import config
    from optiflow.services import node
    with _db() as db:
        shop = db.get(Shop, 1)
        assert barcodes.lens_range(shop) == (1, 89999)
        shop.own_computer = True
        assert barcodes.lens_range(shop) == (90000, 99999)
        with monkeypatch.context() as m:
            m.setattr(config, "is_shop", lambda: True)
            m.setattr(node, "node_number", lambda: 1)
            assert barcodes.lens_range(shop) == (1, 89999)
            assert barcodes.lens_range(db.get(Shop, 3)) is None      # not this computer's shop
        db.rollback()
    # an order that reached head office without codes (an older shop version)
    lens = _stocked_product("BC-RX-BLOCK", 1, 0, kind="lens")
    o = _lens_order(1, lens)
    with _db() as db:
        db.query(LensCode).filter(LensCode.order_id == o.id).delete()
        db.commit()
    _own_computer(1, True)
    try:
        (req,) = _requests(o.id)
        with _db() as db:
            po_id = db.get(StockRequest, req.id).po_id
            for pl in db.execute(select(POLine).where(POLine.po_id == po_id)).scalars():
                barcodes.lens_codes_for_po_line(db, pl)
            db.commit()
    finally:
        _own_computer(1, False)
    codes = _codes(o.id)
    assert len(codes) == 2 and all(c.code.startswith("01") and c.seq >= 90000 for c in codes)
