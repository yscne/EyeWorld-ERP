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
from optiflow.services import labels, tags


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
    assert lab["notes"] and lab["below"] == [("price", "₹ 100.00")]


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
    assert r.status_code == 200 and d["per_sheet"] == 30 and "₹ 1,000.00" in d["html"] and "<svg" in d["html"]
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


# ------------------------------------------------------------ fold-over tags (label printer)
def _tag(s=None, value="01000002", **kw):
    class P:
        sku, name, kind, price, hsn_code = "FR-1", "TR Square", "frame", 2380.0, "9003"
        size, colour, model, brand, category = "51-18-140", "Blue", "1560", None, None
    for k, v in kw.items():
        setattr(P, k, v)
    s = labels.clean({"layout": "tag", "shop_name": "Stylo Optics", **(s or {})})
    return tags.build(P(), s, company="Co", branch="B", value=value), s


def _left(html, side):
    return float(re.search(rf"class='half {side}' style='left:([\d.]+)mm", html).group(1))


def test_a_tag_prints_front_and_back_on_one_page_the_size_of_the_sticker():
    tag, s = _tag()
    html = tags.print_html([(tag, 3)], s, auto_print=True)
    # no size: a page wider than tall makes the browser print it sideways, along the roll
    assert "@page{size:auto;margin:0}" in html and "85mm 12.2mm" not in html and "window.print" in html
    assert ".page{height:min(12.2mm,100vh)}" in html
    assert html.count("<div class='tag'>") == html.count("half front") == html.count("half back") == 3
    # the tail is left blank, the front is the left half, the back the right one
    assert (_left(html, "front"), _left(html, "back")) == (0.0, 27.0)
    left, s = _tag({"tag_side": "left"})
    html = tags.print_html([(left, 1)], s)
    assert (_left(html, "front"), _left(html, "back")) == (31.0, 58.0)


def test_a_tag_can_be_turned_for_printers_that_turn_the_page():
    for turn, size, css in (("90", "12.2mm 85mm", "rotate(90deg)"), ("270", "12.2mm 85mm", "rotate(-90deg)"),
                            ("180", "auto", "rotate(180deg)"), ("45", "auto", "transform:none")):
        tag, s = _tag({"tag_turn": turn})
        html = tags.print_html([(tag, 2)], s)
        assert "@page{size:" + size + ";margin:0}" in html and css in html
        assert "rotate(" not in tags.preview_html([(tag, 1)], s)


def test_tag_printer_correction_keeps_the_roll_preview_and_manual_offsets():
    tag, s = _tag({"offset_x": 0.5})
    items = [(tag, 1)]
    assert "class='ink' style='left:11.50mm" in tags.print_html(items, s)
    assert "class='ink' style='left:0.50mm" in tags.preview_html(items, s)
    assert s["offset_x"] == 0.5
    for settings in ({"tag_origin": "0"}, {"tag_side": "left"}, {"tag_w": 90}):
        assert labels.clean(settings)["tag_origin"] == 0
    assert labels.clean({"tag_tail": 8, "tag_origin": 11})["tag_origin"] == 8


def test_tag_bars_are_whole_printer_dots_and_fit_the_front():
    for value in ("01000002", "FRA-101"):
        tag, s = _tag(value=value)
        width = float(re.search(r"width:([\d.]+)mm", tag["front"]["svg"]).group(1))
        dots = width / len(labels.code128_modules(value)) / 0.125
        assert width <= tags.half(s) and abs(dots - round(dots)) < 0.01
    assert not _tag()[0]["notes"]
    assert any("too long" in n for n in _tag(value="ABCDEFGHIJKLMNOPQRSTUVWXYZ")[0]["notes"])


def test_tag_shows_the_ticked_fields_and_never_cuts_the_price():
    tag, s = _tag({"tag_front": ["price"], "tag_back": ["model"]}, price=1249999.5)
    assert tag["front"]["lines"] == [] and tag["front"]["price"][0] == "₹ 12,49,999.50"
    assert [t for t, _ in tag["back"]["lines"]] == ["1560"]
    tag, s = _tag(name="An extra long product name that can never fit on two lines of such a small tag")
    assert any("cut" in n for n in tag["notes"])
    room = tags.half(s) - 2 * tags.PAD_X
    assert all(tags._width(t, pt) <= room + 0.01 for side in ("front", "back") for t, pt in tag[side]["lines"])
    empty = labels.clean({"layout": "tag", "tag_front": [], "tag_back": []})
    assert empty["tag_front"] == empty["tag_back"] == []


def test_preview_pages_through_tags_and_sheets():
    c = _client()
    with get_sessionmaker("main")() as db:
        sid = db.execute(select(Shop.id).order_by(Shop.id)).scalars().first()
        a = Product(sku="TAG-A", name="First frame", price=100, tax_rate=0.05)
        b = Product(sku="TAG-B", name="Second frame", price=200, tax_rate=0.05)
        db.add_all([a, b])
        db.commit()
        items = json.dumps([{"id": a.id, "copies": 2}, {"id": b.id, "copies": 1}])

    def page(n, layout="tag"):
        r = c.post("/inventory/labels/sheets", data={"shop_id": sid, "items": items, "layout": layout,
                                                     "preview": "1", "page": n, "start": "1"})
        assert r.status_code == 200 and "window.print" not in r.text
        return r.text
    for n, shown, hidden in ((1, "First frame", "Second frame"), (3, "Second frame", "First frame")):
        faces = page(n).split("<h4>Front</h4>")[1]
        assert shown in faces and hidden not in faces
    assert page(99)                                             # past the end: nothing breaks
    assert page(1, "3x10").count("<svg") == 3 and page(2, "3x10").count("class='sheet'") == 1
    r = c.post("/inventory/labels/sheets", data={"shop_id": sid, "items": items, "layout": "tag"})
    assert r.text.count("<div class='tag'>") == 3 and "window.print" in r.text


def test_tag_settings_are_saved_from_the_form():
    c = _client()
    r = c.post("/inventory/labels/settings", data={"shop": "0", "layout": "tag", "has_tag": "1", "tag_w": "90",
                                                   "tag_side": "right", "tag_front": ["price"]}, follow_redirects=False)
    assert r.status_code == 303
    with get_sessionmaker("main")() as db:
        s, _ = labels.load(db, None)
        assert (s["layout"], s["tag_w"], s["tag_side"], s["tag_front"], s["tag_back"]) == ("tag", 90.0, "right", ["price"], [])
        db.query(LabelSetting).delete()
        db.commit()
    d = c.post("/inventory/labels/settings/preview", data={"shop": "0", "layout": "tag"}).json()
    assert d["tag"] and "Out of the printer" in d["html"] and d["size"] == "85 × 12.2 mm"


def test_tag_carries_what_the_earlier_design_did():
    from datetime import datetime
    from optiflow.models import GRN, Category, GRNLine, Supplier
    with get_sessionmaker("main")() as db:
        parent = Category(name="Tag Frames", kind="frame")
        db.add(parent)
        db.flush()
        child = Category(name="TR SQR", kind="frame", parent_id=parent.id)
        old, new = Supplier(code="OLD1", name="Old"), Supplier(code="BLUE", name="Blue")
        db.add_all([child, old, new])
        db.flush()
        p = Product(sku="F-5969", name="Square full rim", model="1560", colour="Black", price=2380, tax_rate=0.05,
                    category_id=child.id)
        db.add(p)
        db.flush()
        for n, (sup, day) in enumerate(((new, 2), (old, 1))):
            g = GRN(number=f"TAG-GRN-{n}", supplier_id=sup.id, shop_id=1, received_date=datetime(2026, 1, day))
            db.add(g)
            db.flush()
            db.add(GRNLine(grn_id=g.id, product_id=p.id, qty=1))
        db.flush()
        vendor = tags.vendor_codes(db, [p.id])[p.id]
        assert vendor == "BLUE"                     # the latest receipt
        tag = tags.build(p, labels.clean({}), company="Stylo Optics", branch="B", value="01005969", vendor=vendor)
        db.rollback()
    assert [t for t, _ in tag["front"]["lines"]] == ["Stylo Optics", "Tag Frames · BLUE"]
    assert (tag["front"]["number"][0], tag["front"]["price"][0]) == ("01005969", "₹ 2,380.00")
    assert [t for t, _ in tag["back"]["lines"]] == ["F-5969 · TR SQR", "1560", "Black", "Square full rim"]
    assert not tag["notes"]
