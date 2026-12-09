"""Barcode labels: the bars scan (checked against reportlab), settings per shop, and printing."""
from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient
from reportlab.graphics.barcode.code128 import Code128
from reportlab.graphics.barcode.eanbc import Ean13BarcodeWidget
from sqlalchemy import select

from test_security_hardening import _login, app  # sets the isolated test env first

from optiflow.db import get_sessionmaker
from optiflow.models import LabelSetting, Product, Shop, StockMove
from optiflow.services import labels


def _client(user="admin", password="OptiFlow#Admin1") -> TestClient:
    c = TestClient(app)
    _login(c, user, password)
    return c


def _reportlab_modules(decomposed: str) -> str:
    return "".join(("1" if ch.isupper() else "0") * ("abcd".index(ch.lower()) + 1) for ch in decomposed)


def test_code128_bars_match_reportlab():
    for v in ["101417", "1014170", "12", "7", "RB-3025-BLK", "0012604000010", "Frame 52", "a b~"]:
        rl = Code128(v)
        rl.validate(), rl.encode(), rl.decompose()
        assert labels.code128_modules(v) == _reportlab_modules(rl.decomposed), v


def test_ean13_bars_match_reportlab_and_bad_numbers_fall_back_to_code128():
    for twelve in ["200000000001", "890103086527", "400638133393"]:
        w = Ean13BarcodeWidget(value=twelve)
        code = twelve + w._checkdigit(twelve)
        sig = [w._tail]
        w._encode_left(code, sig.append)
        sig += [w._sep] + [w._right[int(c)] for c in code[w._start_right:]] + [w._tail]
        assert labels.encode(code, "ean13") == ("".join(sig), "ean13")
    assert labels.encode("101417", "ean13")[1] == "code128"
    assert labels.encode("4006381333932", "ean13")[1] == "code128"   # wrong check digit


def test_settings_are_cleaned_and_sheets_that_do_not_fit_are_adjusted():
    s = labels.clean({"bar_width": "9", "layout": "custom", "cols": "3", "rows": "10",
                      "label_w": "63.5", "label_h": "35", "fields": ["price", "nonsense"], "symbology": "qr"})
    assert s["bar_width"] == 1.0 and s["symbology"] == "code128" and s["fields"] == ["price"]
    g = labels.fit(s)
    assert (g["cols"], g["rows"], g["adjusted"]) == (3, 8, True)
    fresh = labels.clean({})
    assert fresh["show_number"] and fresh["fields"] == ["product_code", "price"]
    preset = labels.clean({"layout": "3x10", "label_h": "99"})
    assert labels.fit(preset)["per_sheet"] == 30 and not labels.fit(preset)["adjusted"]


def test_long_codes_get_narrower_bars_instead_of_spilling_off_the_label():
    class P:
        sku = barcode = "ABCDEFGHIJKLMNOPQRST"
        name, kind, price, tax_rate, hsn_code, size, colour = "x", "frame", 100.0, 0.05, "", "", ""
        category = brand = None
    s = labels.clean({"layout": "5x13", "fields": ["price"]})
    lab = labels.label(P(), s, company="Co", branch="B")
    width = float(re.search(r"width:([\d.]+)mm", lab["svg"]).group(1))
    assert width <= s["label_w"] - 2 * labels.PAD
    assert lab["notes"] and lab["below"] == [("price", "₹ 105.00")]


def test_a_shop_can_keep_its_own_settings_and_go_back_to_the_company_default():
    with get_sessionmaker("main")() as db:
        db.query(LabelSetting).delete()
        shop = db.execute(select(Shop).order_by(Shop.id)).scalars().first()
        assert labels.load(db, shop.id)[1] == "default"
        labels.save(db, None, {"layout": "3x8", "fields": ["product_code"]})
        assert labels.load(db, shop.id) == (labels.clean({"layout": "3x8", "fields": ["product_code"]}), "company")
        labels.save(db, shop.id, {"layout": "4x12", "fields": ["price"]})
        s, src = labels.load(db, shop.id)
        assert (s["layout"], src) == ("4x12", "shop")
        labels.reset(db, shop.id)
        assert labels.load(db, shop.id)[0]["layout"] == "3x8"
        db.commit()


def test_pages_preview_and_print_a_sheet():
    c = _client()
    with get_sessionmaker("main")() as db:
        shop = db.execute(select(Shop).order_by(Shop.id)).scalars().first()
        p = Product(sku="LBL-101417", barcode="", name="Label test frame", price=1000, tax_rate=0.05)
        db.add(p)
        db.flush()
        db.add(StockMove(product_id=p.id, shop_id=shop.id, qty=3, reason="opening"))
        db.commit()
        pid, sid = p.id, shop.id
    assert c.get("/inventory/labels/settings").status_code == 200
    r = c.post("/inventory/labels/settings", data={"shop": "0", "layout": "3x10", "fields": ["product_code", "price"],
                                                   "show_number": "on", "bar_height": "10", "bar_width": "0.33"},
               follow_redirects=False)
    assert r.status_code == 303
    r = c.post("/inventory/labels/settings/preview", data={"shop": "0", "layout": "3x10", "fields": ["price"],
                                                           "sample": "LBL-101417"})
    d = r.json()
    assert r.status_code == 200 and d["per_sheet"] == 30 and "₹ 1,050.00" in d["html"] and "<svg" in d["html"]
    page = c.get(f"/inventory/labels?shop={sid}")
    assert page.status_code == 200 and "LBL-101417" in page.text
    r = c.post("/inventory/labels/sheets", data={"shop_id": sid, "items": json.dumps([{"id": pid, "copies": 32}]),
                                                 "layout": "setting", "start": "3"})
    assert r.status_code == 200
    assert r.text.count("class='sheet'") == 2                 # 2 skipped + 32 labels = 34 > 30
    assert r.text.count("<svg") == 32 and "window.print" in r.text


def test_a_cashier_can_neither_print_labels_nor_change_their_settings():
    cashier = _client("cashier", "Counter#Sale7")
    assert cashier.get("/inventory/labels", follow_redirects=False).status_code in (303, 307, 403)
    r = cashier.post("/inventory/labels/settings", data={"shop": "0"}, follow_redirects=False)
    assert r.status_code in (303, 307, 403)
