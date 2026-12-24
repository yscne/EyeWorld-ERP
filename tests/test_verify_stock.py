"""Verify Stock: a rack's products, their current and physical stock, and the difference."""
from __future__ import annotations

import json
import re

from sqlalchemy import func, select

from optiflow.models import JournalLine, JournalEntry, Product, ProductRack, StockCount, StockMove, Transfer, TransferLine
from optiflow.services import racks
from optiflow.services.common import stock_on_hand
from test_counter_workflows import _admin
from test_shops import _tied_to
from tests.test_visit_flow import _db, _login


def _product(sku: str, qty: float = 0, shop: int = 1, cost: float = 10) -> int:
    with _db() as db:
        p = Product(sku=sku, name=f"Frame {sku}", kind="frame", cost=cost, price=100, model="M1", colour="Black", active=True)
        db.add(p)
        db.flush()
        if qty:
            db.add(StockMove(product_id=p.id, shop_id=shop, qty=qty, unit_cost=cost, reason="opening"))
        db.commit()
        return p.id


def _put(client, rack, *ids, shop=1):
    return client.post("/inventory/racks/set", data={"shop_id": shop, "rack": rack, "ids": json.dumps(ids)})


def _save(client, rack, counts, finish=True, shop=1):
    body = [{"id": i, "qty": q, "shown": s} for i, (q, s) in counts.items()]
    return client.post("/inventory/verify", data={"shop_id": shop, "rack": rack, "finish": "1" if finish else "0",
                                                  "lines": json.dumps(body)}, follow_redirects=False)


def _sheet(client, rack, shop=1) -> dict:
    page = client.get(f"/inventory/verify?shop={shop}&rack={rack}")
    assert page.status_code == 200
    found = re.search(r"^(\[.*\])\.forEach\(add\)", page.text, re.M)
    return {x["product_id"]: x for x in json.loads(found.group(1))}


def _have(pid, shop=1):
    with _db() as db:
        return stock_on_hand(db, pid, shop)


def test_a_rack_lists_its_products_and_finishing_corrects_the_stock():
    c = _admin()
    a, b, left = _product("VS-A", 5), _product("VS-B", 3), _product("VS-C", 7)
    assert _put(c, " vs-01 ", a, b, left).json() == {"changed": 3, "rack": "VS-01"}
    sheet = _sheet(c, "vs-1")                       # leading zeros do not matter
    assert {i: x["system_qty"] for i, x in sheet.items()} == {a: 5, b: 3, left: 7}
    assert sheet[a]["model"] == "M1" and sheet[a]["price"] == 100
    r = _save(c, "VS-01", {a: (3, 5), b: (4, 3), left: (None, 7)})
    assert r.status_code == 303 and r.headers["location"].startswith("/counts/")
    assert (_have(a), _have(b), _have(left)) == (3, 4, 7)      # not counted: not touched
    cid = int(re.search(r"/counts/(\d+)", r.headers["location"]).group(1))
    with _db() as db:
        sc = db.get(StockCount, cid)
        assert (sc.status, sc.rack, sc.variance_value) == ("posted", "VS-01", -10) and sc.posted_at and sc.posted_by
        je = db.execute(select(JournalEntry.id).where(JournalEntry.ref_type == "stock_count", JournalEntry.ref_id == cid)).scalar_one()
        dr, cr = db.execute(select(func.sum(JournalLine.debit), func.sum(JournalLine.credit)).where(JournalLine.entry_id == je)).one()
        assert dr == cr == 10
    page = c.get(f"/counts/{cid}").text
    assert "Frame VS-A" in page and "not counted" in page and "VS-01" in c.get("/counts").text
    assert c.post(f"/counts/{cid}/post", follow_redirects=False).status_code == 400


def test_a_count_can_be_continued_and_is_not_posted_over_a_sale():
    c = _admin()
    a = _product("VS-D", 5)
    _put(c, "VS-2", a)
    assert "saved=1" in _save(c, "VS-2", {a: (5, 5)}, finish=False).headers["location"]
    assert _have(a) == 5 and _sheet(c, "VS-2")[a]["counted_qty"] == 5
    with _db() as db:
        cid = db.execute(select(StockCount.id).where(StockCount.rack == "VS-2")).scalar_one()
        db.add(StockMove(product_id=a, shop_id=1, qty=-1, unit_cost=10, reason="sale"))
        db.commit()
    assert c.get(f"/counts/{cid}", follow_redirects=False).headers["location"].startswith("/inventory/verify")
    assert c.post(f"/counts/{cid}/post", follow_redirects=False).status_code == 400
    assert c.post(f"/counts/{cid}/save", follow_redirects=False).status_code == 400
    r = _save(c, "VS-2", {a: (5, 5)})               # the page still shows 5, one was just sold
    assert "/inventory/verify" in r.headers["location"] and _have(a) == 4
    assert "Not finished" in c.get(r.headers["location"]).text and _sheet(c, "VS-2")[a]["recheck"]
    assert "/counts/" in _save(c, "VS-2", {a: (4, 4)}).headers["location"] and _have(a) == 4
    with _db() as db:                               # one count, not three
        assert db.scalar(select(func.count(StockCount.id)).where(StockCount.rack == "VS-2")) == 1


def test_stock_sent_to_another_shop_is_not_expected_on_the_shelf():
    c = _admin()
    a = _product("VS-E", 5)
    _put(c, "VS-3", a)
    with _db() as db:
        t = Transfer(number="VS-TR", from_shop=1, to_shop=2, status="in_transit")
        db.add(t)
        db.flush()
        db.add(TransferLine(transfer_id=t.id, product_id=a, qty=2, unit_cost=10))
        db.commit()
    x = _sheet(c, "VS-3")[a]
    assert (x["system_qty"], x["away"]) == (3, 2)
    _save(c, "VS-3", {a: (3, 3)})
    assert _have(a) == 5                            # the transfer takes its 2 when it arrives
    with _db() as db:
        db.execute(Transfer.__table__.update().where(Transfer.number == "VS-TR").values(status="cancelled"))
        db.commit()


def test_racks_are_per_shop_and_move():
    c = _admin()
    a = _product("VS-F", 2)
    _put(c, "VS-4", a)
    _put(c, "VS-9", a, shop=2)
    assert a in _sheet(c, "VS-4") and a not in _sheet(c, "VS-9") and a in _sheet(c, "VS-9", shop=2)
    _put(c, "VS-5", a)
    assert a not in _sheet(c, "VS-4") and a in _sheet(c, "VS-5")
    assert c.get("/inventory/verify/find?shop=1&code=VS-F").json()["line"]["rack"] == "VS-5"
    assert c.get("/inventory/verify/find?shop=1&code=NOSUCH").json() == {"line": None}
    _put(c, "", a)
    assert a in _sheet(c, "-")                      # in stock without a rack
    assert _put(c, "!!", a).status_code == 400
    with _db() as db:
        # two computers each added a row: the newest counts, and the next change tidies up
        db.add(ProductRack(shop_id=1, product_id=a, rack="VS-7"))
        db.commit()
        assert racks.racks_of(db, 1)[a] == "VS-7"
        assert racks.set_rack(db, 1, [a], "VS-8") == 1
        db.commit()
        assert db.scalar(select(func.count(ProductRack.id)).where(ProductRack.shop_id == 1, ProductRack.product_id == a)) == 1


def test_bad_quantities_are_refused_and_change_nothing():
    c = _admin()
    a = _product("VS-G", 5)
    _put(c, "VS-6", a)
    for q in (-1, "abc", "nan", "inf"):
        assert "error=" in _save(c, "VS-6", {a: (q, 5)}).headers["location"]
    assert "error=" in _save(c, "VS-6", {a: (None, 5)}).headers["location"]
    for raw in ("rubbish", "[1]", "{}x"):
        assert c.post("/inventory/verify", data={"shop_id": 1, "rack": "VS-6", "lines": raw}, follow_redirects=False).status_code == 400
    assert _have(a) == 5
    page = c.get("/inventory/verify?shop=1&rack=VS-6&error=%3Cscript%3Ebad").text
    assert "<script>bad" not in page


def test_only_stock_roles_and_only_the_own_shop():
    a = _product("VS-H", 5, shop=3)
    assert _put(_admin(), "VS-H3", a, shop=3).status_code == 200
    cashier = _login("vs_cashier", "cashier")
    assert cashier.get("/inventory/verify").status_code == 403 and cashier.get("/inventory/racks").status_code == 403
    assert _put(cashier, "X", a).status_code == 403 and _save(cashier, "X", {a: (1, 5)}).status_code == 403
    with _tied_to(2) as c:
        assert "VS-H3" not in c.get("/inventory/verify?shop=3").text
        assert _put(c, "VS-H4", a, shop=3).status_code == 403
        assert _save(c, "VS-H3", {a: (0, 5)}, shop=3).status_code == 403
    assert _have(a, 3) == 5


def test_a_count_keeps_the_day_it_was_counted():
    from datetime import date, timedelta
    c = _admin()
    a = _product("VS-DAY", 5)
    _put(c, "VS-DAY", a)
    today, day = date.today(), date.today() - timedelta(days=3)

    def post(on, finish="0"):
        return c.post("/inventory/verify", data={"shop_id": 1, "rack": "VS-DAY", "finish": finish, "count_date": str(on),
                      "lines": json.dumps([{"id": a, "qty": 4, "shown": 5}])}, follow_redirects=False)
    page = "/inventory/verify?shop=1&rack=VS-DAY"
    assert f'value="{today}" max="{today}"' in c.get(page).text           # today unless changed
    for wrong in (today + timedelta(days=1), "31-31-2026"):
        assert "error=" in post(wrong).headers["location"]
    with _db() as db:
        assert not racks.open_count(db, 1, "VS-DAY")
    post(day)
    assert f'value="{day}" max="{today}"' in c.get(page).text             # the draft keeps its day
    done = post(day, "1").headers["location"]
    assert f"Counted on {day:%d/%m/%Y}" in c.get(done).text and f"{day:%d/%m/%Y}" in c.get("/counts").text
    assert _have(a) == 4
    with _db() as db:                                                     # the correction itself is dated now
        move = db.execute(select(StockMove).where(StockMove.product_id == a, StockMove.reason == "adjust")).scalar_one()
        assert move.moved_at.date() > day
