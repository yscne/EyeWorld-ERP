"""Stock Levels by shop, the same free stock everywhere, and what a shop owes
head office on the Payables page."""
from __future__ import annotations

import json
import re

from test_counter_workflows import _admin, _order, _post_order, _stocked_product
from test_head_office import _head_office, _shop_user
from test_ho_supply_flow import _checked_stock, _db
from test_shop_rates import _ho_id, _move, _rates  # noqa: F401  (shop 2 at 10 %, shop 3 at 25 %)

from optiflow.models import Product, StockMove
from optiflow.services.common import free_stock


def _row(page: str, code: str) -> list[str]:
    """The cells of the Stock Levels row for this barcode."""
    m = re.search(r'<tr>\s*<td class="mono">' + re.escape(code) + r'</td>(.*?)</tr>', page, re.S)
    assert m, code
    return [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", m.group(1), re.S)]


def _code(pid: int) -> str:
    with _db() as db:
        return db.get(Product, pid).item_no


def test_stock_levels_show_the_shop_picked_and_every_shop_side_by_side():
    pid = _stocked_product("LVL-FRAME", 1, 3)
    with _db() as db:
        db.add(StockMove(product_id=pid, shop_id=3, qty=5, unit_cost=40, reason="opening"))
        db.commit()
    code, client = _code(pid), _admin()
    one = client.get("/inventory", params={"shop": 1}).text
    assert _row(one, code)[3:6] == ["3", "", "3"]          # in shop, held, free to sell
    assert _row(client.get("/inventory", params={"shop": 3}).text, code)[3] == "5"
    # the top-bar shop is the default
    client.cookies.set("of_shop", "3")
    assert _row(client.get("/inventory").text, code)[3] == "5"
    every = client.get("/inventory", params={"shop": "all"}).text
    assert "All shops" in every and _row(every, code)[-3] == "8"
    # a shop login sees its own shop only
    with _shop_user(1) as shop:
        page = shop.get("/inventory", params={"shop": "all"}).text
        assert '<option value="all"' not in page and _row(page, code)[3] == "3"
        # another shop's stock is not theirs to see: the page stays on their shop
        assert _row(shop.get("/inventory", params={"shop": 3}).text, code)[3] == "3"


def test_held_stock_is_free_stock_less_holds_on_every_screen():
    pid = _stocked_product("LVL-HELD", 1, 3)
    code, client = _code(pid), _admin()
    _order(_post_order(client, shop_id="1", customer_name="Held Buyer", customer_phone="9000066611",
                       lines=json.dumps([{"product_id": pid, "qty": 1, "unit_price": 100}])))
    with _db() as db:
        assert free_stock(db, 1).get(pid) == 2
    assert _row(client.get("/inventory", params={"shop": 1}).text, code)[3:6] == ["3", "1", "2"]
    hit = client.get("/api/products/search", params={"q": code, "shop_id": 1}).json()
    assert hit[0]["stock"] == 2 and hit[0]["exact"] is True
    assert client.get("/api/pos/stock", params={"shop_id": 1, "ids": str(pid)}).json() == {str(pid): 2}


def test_order_search_finds_by_brand_and_words_and_lists_stock_first():
    client = _admin()
    with _db() as db:
        from optiflow.models import Brand
        b = Brand(name="Lvlbrand")
        db.add(b)
        db.flush()
        out = Product(sku="LVL-OUT", name="Aviator gold", price=100, brand_id=b.id, colour="Gold")
        stocked = Product(sku="LVL-IN", name="Aviator gold", price=100, brand_id=b.id, colour="Gold")
        db.add_all([out, stocked])
        db.flush()
        db.add(StockMove(product_id=stocked.id, shop_id=1, qty=2, unit_cost=40, reason="opening"))
        db.commit()
        ids = out.id, stocked.id
    hits = client.get("/api/products/search", params={"q": "lvlbrand gold", "shop_id": 1}).json()
    assert [h["id"] for h in hits] == [ids[1], ids[0]] and hits[0]["brand"] == "Lvlbrand"
    assert {"model", "colour", "cat", "power", "offer"} <= set(hits[0])


def test_payables_show_what_a_shop_owes_head_office_once_it_receives_a_parcel():
    ho = _head_office()
    pid = _checked_stock(ho, "LVL-OWE", 4)
    tr = _move(ho, pid, 2, 4)
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    page = _admin().get("/accounting/payables").text
    assert "Owed to Head Office" in page and tr.number in page and "/head-office/shop-accounts/2" in page
    # a login tied to a shop sees its own shop only, and cannot record head office's payments
    from types import SimpleNamespace
    from optiflow.routers.accounting_rt import _owed_to_ho
    with _db() as db:
        assert {r["shop"].id for r in _owed_to_ho(db, SimpleNamespace(shop_id=2))} == {2}
        assert not [r for r in _owed_to_ho(db, SimpleNamespace(shop_id=3)) if r["shop"].id != 3]


def test_goods_sent_to_a_shop_leave_head_office_stock_at_once():
    from optiflow.services.common import on_shelf, stock_by_shop, stock_map
    ho, hid = _head_office(), _ho_id()
    pid = _checked_stock(ho, "LVL-SENT", 5)
    code, client = _code(pid), _admin()
    tr = _move(ho, pid, 2, 4)                       # sent, not received yet
    with _db() as db:
        assert stock_map(db, hid).get(pid) == 5      # still on head office's books
        assert on_shelf(db, hid).get(pid) == 1 and free_stock(db, hid).get(pid) == 1
        assert stock_by_shop(db, [hid, 2])[hid].get(pid) == 1
    assert _row(client.get("/inventory", params={"shop": hid}).text, code)[3:6] == ["1", "", "1"]
    there = _row(client.get("/inventory", params={"shop": 2}).text, code)
    assert there[3] == "0" and there[6] == "4"      # on the way to the shop
    every = _row(client.get("/inventory", params={"shop": "all"}).text, code)
    assert every[-4:-2] == ["4", "5"]               # on the way, total
    page = client.get("/head-office").text
    row = re.search(r"<tr><td>[^<]*<span class=\"muted small mono\">LVL-SENT</span>(.*?)</tr>", page, re.S).group(1)
    assert [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)] == ["1", "—", "—", "1"]
    client.cookies.set("of_shop", str(hid))
    labels = client.get("/inventory/labels", params={"shop": hid}).text
    assert re.search(r'"code": "LVL-SENT"[^}]*"stock": 1\b', labels)
    # Products & Prices: this shop's own stock, and every shop's beside it
    line = re.search(r'<td class="mono">LVL-SENT</td>(.*?)</tr>', client.get("/products").text, re.S).group(1)
    assert "<b>1</b>" in line and '<td class="num muted">5</td>' in line
    with _shop_user(2) as shop:
        assert shop.post(f"/transfers/{tr.id}/receive", follow_redirects=False).status_code == 303
    assert _row(client.get("/inventory", params={"shop": hid}).text, code)[3] == "1"
    assert _row(client.get("/inventory", params={"shop": 2}).text, code)[3] == "4"


def test_when_everything_is_sent_the_item_is_gone_from_head_office_and_the_till_cannot_sell_it():
    ho, hid = _head_office(), _ho_id()
    pid = _checked_stock(ho, "LVL-ALLSENT", 2)
    code, client = _code(pid), _admin()
    _move(ho, pid, 2, 2)
    assert f">{code}<" not in client.get("/inventory", params={"shop": hid}).text
    assert "LVL-ALLSENT" not in client.get("/head-office").text.split('id="stock"')[1].split('id="franchises"')[0]
    # a shop that sent its piece to another shop cannot sell it as well
    from fastapi import HTTPException
    from optiflow.models import Transfer, TransferLine
    from optiflow.routers.pos_rt import _not_held
    import pytest
    mine = _stocked_product("LVL-BRANCH", 1, 1)
    with _db() as db:
        t = Transfer(number="TRF-LVL-1", from_shop=1, to_shop=3, status="in_transit", created_by=1)
        db.add(t)
        db.flush()
        db.add(TransferLine(transfer_id=t.id, product_id=mine, qty=1, unit_cost=40))
        db.commit()
        with pytest.raises(HTTPException) as e:
            _not_held(db, 1, [{"product_id": mine, "qty": 1}])
        assert "on the way to another shop" in e.value.detail
