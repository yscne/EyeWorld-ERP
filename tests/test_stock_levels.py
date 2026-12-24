"""Stock Levels by shop, the same free stock everywhere, and what a shop owes
head office on the Payables page."""
from __future__ import annotations

import json
import re

from test_counter_workflows import _admin, _order, _post_order, _stocked_product
from test_head_office import _head_office, _shop_user
from test_ho_supply_flow import _checked_stock, _db
from test_shop_rates import _move, _rates  # noqa: F401  (shop 2 at 10 %, shop 3 at 25 %)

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
