"""Splitting a sales order, and reading glasses asking for a power."""
from __future__ import annotations

import json

from sqlalchemy import select

from test_counter_workflows import _admin, _order, _post_order, _stocked_product
from test_visit_flow import _db, _line

from optiflow.models import Category, CustomerAdvance, Product, SalesOrder, SalesOrderLine
from optiflow.services import orders as order_svc
from optiflow.services.tax_categories import Lookup


def _lines(order_id: int) -> list[SalesOrderLine]:
    with _db() as db:
        return list(db.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order_id)
                               .order_by(SalesOrderLine.id)).scalars())


def test_reading_glasses_ask_for_a_power():
    with _db() as db:
        cat = db.execute(select(Category).where(Category.name == "Reading Glasses")).scalar_one()
        assert cat.has_power
        p = Product(sku="READ250", name="Reader +2.50", kind="frame", price=500, category_id=cat.id)
        db.add(p)
        db.flush()
        assert Lookup(db).has_power(p)
        db.rollback()
    form = _admin().get("/orders/new").text
    assert 'id="rxView"' in form and '"kind": "frame"' in form


def test_part_of_an_order_moves_to_a_new_order_with_its_discount_and_extra_money():
    client = _admin()
    frame, lens = _stocked_product("SPLITF", 1, 5), _stocked_product("SPLITL", 1, 5, kind="lens")
    order = _order(_post_order(client, customer_name="Split Me", customer_phone="9000088001", lines=json.dumps([
        _line(frame, 1000, 2, disc_pct=10), _line(lens, 500, 1, rx_eye="od", rx_sph=-1.25)])))
    client.post(f"/orders/{order.id}/collect", data={"amount": "1500", "method": "card"})
    f_line, l_line = _lines(order.id)
    before = order.total
    page = client.get(f"/orders/{order.id}").text
    assert "Split order" in page and f'name="move_{f_line.id}"' in page

    r = client.post(f"/orders/{order.id}/split", data={f"move_{f_line.id}": "1", f"move_{l_line.id}": "1"},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    new_id = int(r.headers["location"].rsplit("/", 1)[1])
    with _db() as db:
        old, new = db.get(SalesOrder, order.id), db.get(SalesOrder, new_id)
        assert new.customer_id == old.customer_id and new.note == f"Split from {old.number}"
        assert round(old.total + new.total, 2) == round(before, 2)
        old_money, new_money = order_svc.order_money(db, old), order_svc.order_money(db, new)
        # 1500 paid: the frame left here costs less, the rest went with the new order
        assert old_money["held"] == round(old.total, 2)
        assert round(old_money["held"] + new_money["held"], 2) == 1500
        assert sum(a.amount for a in db.execute(select(CustomerAdvance).where(
            CustomerAdvance.customer_id == old.customer_id)).scalars()) == 1500
    (left,) = _lines(order.id)
    moved = sorted(_lines(new_id), key=lambda m: m.product_id != frame)
    assert left.qty == 1 and left.discount == 100
    assert [(m.qty, m.discount, m.rx_eye, m.rx_sph) for m in moved] == [(1, 100, "", None), (1, 0, "od", -1.25)]
    assert "split into" in client.get(f"/orders/{order.id}").text
    assert f"split from" in client.get(f"/orders/{new_id}").text

    whole = client.post(f"/orders/{order.id}/split", data={f"move_{left.id}": "1"})
    assert whole.status_code == 409 and "whole order" in whole.text
    too_many = client.post(f"/orders/{new_id}/split", data={f"move_{moved[0].id}": "3"})
    assert too_many.status_code == 409
