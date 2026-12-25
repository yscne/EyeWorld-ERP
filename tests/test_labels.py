"""Barcode labels: the bars scan (checked against reportlab), settings per shop, and printing."""
from __future__ import annotations

import base64
import json
import re
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from reportlab.graphics.barcode.code128 import Code128
from reportlab.graphics.barcode.eanbc import Ean13BarcodeWidget
from sqlalchemy import delete, select

from test_security_hardening import _login, app  # sets the isolated test env first

from optiflow.db import get_sessionmaker
from optiflow.models import LabelSetting, Product, Shop, StockMove
from optiflow.services import dots, labels, tags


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
def _tag(s=None, value="01000002", dpi=203, vendor="", **kw):
    class P:
        sku, name, kind, price, hsn_code = "1000002", "Aviator Classic", "frame", 2599.0, "9003"
        size, colour, model, brand, category = "58-14-135", "Black", "1560", None, None
    for k, v in kw.items():
        setattr(P, k, v)
    s = labels.clean({"layout": "tag", "shop_name": "Stylo Optics", **(s or {})}) | {"tag_dpi": dpi}
    return tags.build(P(), s, company="Co", branch="B", value=value, vendor=vendor), s


def _texts(tag, side):
    return [ln["text"] for ln in tag[side]["lines"]]


def _unpack(job, n=0):
    return Image.frombytes("1", (job["wide"], job["high"]), zlib.decompress(base64.b64decode(job["tags"][n]["dots"]), -15))


@pytest.fixture(params=["this computer's", "reportlab's"])
def font(request, monkeypatch):
    """The build server has no Arial: everything must also fit with the font that comes along."""
    if request.param == "reportlab's":
        monkeypatch.setattr(dots, "_FONTS", dots._FONTS[-1:])
        monkeypatch.setattr(dots, "_SPARE", ())
    dots._faces.cache_clear(), dots._letter.cache_clear()
    yield
    dots._faces.cache_clear(), dots._letter.cache_clear()


LONG = {"name": "An extra long product name that can never fit on two lines of such a small tag", "price": 1249999.5,
        "model": "ABCDEFGHIJ-1234567890", "vendor": "SUPPLIER"}


@pytest.mark.parametrize("dpi", [203, 300, 600])
@pytest.mark.parametrize("side", ["right", "left"])
@pytest.mark.parametrize("more", [{}, LONG], ids=["usual", "long"])
def test_everything_prints_inside_the_two_halves_of_the_sticker(font, dpi, side, more):
    tag, s = _tag({"tag_side": side}, dpi=dpi, **more)
    im, d = tags.picture(tag, s), dots.per_mm(dpi)
    assert im.size == (round(85 * d), round(11.8 * d))              # the paper across, one sticker down
    start = 0.6 if side == "right" else 85 - 0.6 - 54
    for left in (start, start + 27):                                # front, back: the roll may sit 1.4 mm off
        x0, y0, x1, y1 = (v / d for v in im.crop((round(left * d), 0, round((left + 27) * d), im.height)).getbbox())
        assert x0 >= 1.4 and x1 <= 27 - 1.4 and y0 >= 1.0 and y1 <= 11.2       # only the commas of a price hang so low
    im.paste(0, (round(start * d), 0, round((start + 54) * d), im.height))
    assert im.getbbox() is None                                     # nothing beside the sticker or on its tail


@pytest.mark.parametrize("dpi", [203, 300, 600])
def test_the_bars_on_the_tag_read_as_the_code(dpi):
    for value in ("01000002", "FRA-101", "1234567"):
        tag, s = _tag(value=value, dpi=dpi)
        b, im = tag["front"]["bars"], tags.picture(tag, s)
        x, d = round(tags.body_left(s) * dots.per_mm(dpi)), dots.per_mm(dpi)
        assert b["h"] / d >= 2.9                                    # taller than the earlier software's 2.4 mm
        assert b["dot"] / d >= 0.19 or not value.isdigit()          # every shop's barcode, and the old 7-digit codes
        for y in (b["y"], b["y"] + b["h"] - 1):
            row = "".join("1" if im.getpixel((n, y)) else "0" for n in range(x, x + round(27 * d))).strip("0")
            runs = [m.group() for m in re.finditer("1+|0+", row)]
            assert all(len(r) % b["dot"] == 0 for r in runs)
            assert "".join(r[0] * (len(r) // b["dot"]) for r in runs) == labels.code128_modules(value).strip("0")
    assert not _tag(dpi=dpi)[0]["notes"]
    assert any("too long" in n for n in _tag(value="ABCDEFGHIJKLMNOPQRSTUVWXYZ")[0]["notes"])


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize("face", labels.FONTS)
def test_every_font_fits_the_tag_and_leaves_the_bars_alone(face, dpi):
    for more in ({}, LONG):
        tag, s = _tag({"font": face}, dpi=dpi, **more)
        plain, p = _tag(dpi=dpi, **more)
        im, d = tags.picture(tag, s), dots.per_mm(dpi)
        assert s["font"] == face and {k: tag["front"]["bars"][k] for k in ("x", "dot", "modules")} == {
            k: plain["front"]["bars"][k] for k in ("x", "dot", "modules")}
        assert tag["front"]["bars"]["h"] / d >= 2.4
        for left in (0.6, 27.6):
            x0, y0, x1, y1 = (v / d for v in im.crop((round(left * d), 0, round((left + 27) * d), im.height)).getbbox())
            assert x0 >= 1.4 and x1 <= 27 - 1.4 and y0 >= 0.9 and y1 <= 11.2
        im.paste(0, (round(0.6 * d), 0, round(54.6 * d), im.height))
        assert im.getbbox() is None
        if face != "arial" and face in dict(dots.fonts()):          # it really is another font
            assert tags.picture(tag, s).tobytes() != tags.picture(plain, p).tobytes()
            assert tags.trial_picture(s).tobytes() != tags.trial_picture(p).tobytes()


def test_the_font_is_chosen_in_the_label_settings_and_a_missing_one_prints_in_arial(monkeypatch):
    client = _client()
    page = client.get("/inventory/labels/settings").text
    for key, name in dots.fonts():
        assert f'<option value="{key}"' in page and name in page
    form = {"shop": "0", "layout": "tag", "has_tag": "1", "font": "tahoma", "tag_text": "8", "tag_front": ["price"], "tag_back": ["model"]}
    assert client.post("/inventory/labels/settings", data=form, follow_redirects=False).status_code == 303
    assert '<option value="tahoma" selected' in client.get("/inventory/labels/settings").text or "tahoma" not in dict(dots.fonts())
    assert labels.clean({"font": "comic"})["font"] == "arial"
    sheet = labels.clean({"font": "times", "layout": "3x10"})
    assert "font-family:'Times New Roman'" in labels.sheets_html([], sheet)
    with monkeypatch.context() as m:        # settings made on a computer that has more fonts
        m.setattr(dots, "_CHOICES", {k: () for k in dots._CHOICES})
        dots._faces.cache_clear(), dots._letter.cache_clear()
        assert dots.fonts() == [("arial", "Arial")]
        (tag, s), (plain, p) = _tag({"font": "tahoma"}), _tag()
        assert tags.picture(tag, s).tobytes() == tags.picture(plain, p).tobytes()
    dots._faces.cache_clear(), dots._letter.cache_clear()
    with get_sessionmaker("main")() as db:      # the other tests start from the standard settings
        db.execute(delete(LabelSetting).where(LabelSetting.shop_id.is_(None)))
        db.commit()


def test_tag_shows_the_ticked_fields_and_never_cuts_the_price(font):
    tag, s = _tag({"tag_front": ["price"], "tag_back": ["model"]}, price=1249999.5)
    assert _texts(tag, "front") == ["01000002", "₹ 12,49,999.50"] and _texts(tag, "back") == ["1560"]
    tag, _ = _tag(**LONG)
    assert "₹ 12,49,999.50" in _texts(tag, "front") and any("cut" in n for n in tag["notes"])
    assert _texts(tag, "front")[1].endswith("SUPPLIER")             # the long word gives way, the code stays whole
    empty = labels.clean({"layout": "tag", "tag_front": [], "tag_back": []})
    assert empty["tag_front"] == empty["tag_back"] == []


def test_letters_the_font_lacks_and_strange_text_do_not_stop_a_tag(font):
    tag, s = _tag(name="അവിയേറ്റർ 😀 \u0007 Ünï", colour="", model="")
    assert tags.picture(tag, s).getbbox()


def _check_pdf(data, copies, w=85, h=11.8):
    assert data.startswith(b"%PDF-")
    assert b"/PrintScaling /None" in data and b"/N /Print" in data
    boxes = re.findall(rb"/MediaBox\s*\[\s*0 0 ([\d.]+) ([\d.]+)", data)
    assert len(boxes) == copies
    for width, height in boxes:
        assert float(width) * 25.4 / 72 == pytest.approx(w, abs=.001)
        assert float(height) * 25.4 / 72 == pytest.approx(h, abs=.001)


def test_browser_stickers_keep_their_size_and_reuse_the_image_for_copies():
    tag, s = _tag({"tag_w": 90, "tag_h": 12})
    data = tags.pages_pdf([(tags.picture(tag, s), 3)], s, "Test")
    _check_pdf(data, 3, 90, 12)
    assert data.count(b"/Subtype /Form") == 1


@pytest.mark.parametrize("dpi", [203, 300, 600])
@pytest.mark.parametrize("shift", [(-.75, -.75), (.75, .75)])
def test_browser_calibration_preserves_every_dot(dpi, shift):
    tag, s = _tag(dpi=dpi)
    moved = s | {"browser_shift": shift}
    for draw in (tags.trial_picture, lambda settings: tags.picture(tag, settings)):
        original, result = draw(s), draw(moved)
        x, y = (round(mm * dots.per_mm(dpi)) for mm in shift)
        left, top, right, bottom = original.getbbox()
        assert result.getbbox() == (left + x, top + y, right + x, bottom + y)
        assert result.crop(result.getbbox()).tobytes() == original.crop(original.getbbox()).tobytes()


def test_test_sticker_and_product_pdf_match_printer_dots():
    tag, s = _tag()
    for im in (tags.trial_picture(s), tags.picture(tag, s)):
        data = tags.pages_pdf([(im, 1)], s, "Test")
        # Decode the first ReportLab form and its one-bit inline image.
        stream = re.search(rb"stream\n(.*?)endstream", data, re.S).group(1)
        form = zlib.decompress(base64.a85decode(stream.strip(), adobe=True))
        assert b"/BPC 1 " in form
        payload = form.split(b" ID\n", 1)[1].split(b"\nEI", 1)[0]
        pixels = zlib.decompress(base64.a85decode(payload.strip(), adobe=True))
        paper = Image.frombytes("1", im.size, pixels)
        assert paper.convert("L").tobytes() == im.convert("L").point(lambda v: 255 - v).tobytes()


def test_the_app_gets_the_same_dots_as_the_preview():
    tag, s = _tag()
    im = tags.picture(tag, s)
    job = tags.job([(im, 2), (im, 0)], s, "T")
    assert (job["paper"], job["height"], job["dpi"], job["wide"], job["high"]) == (85.0, 11.8, 203, 680, 94)
    assert [t["copies"] for t in job["tags"]] == [2] and _unpack(job).tobytes() == im.tobytes()


def test_the_page_and_the_windows_app_speak_the_same_language():
    root = Path(tags.__file__).parents[2]
    page = (root / "optiflow/static/js/tag-print.js").read_text(encoding="utf-8")
    app_ = (root / "windows/app/LabelPrinter.cs").read_text(encoding="utf-8")
    asked = set(re.findall(r"ask\('(\w+)'", page))
    assert asked == set(re.findall(r'case "(\w+)":', app_)) == {"printers", "choose", "move", "setup", "print", "stop"}
    for name in tags.job([], labels.clean({}), ""):
        assert f'"{name}"' in app_, name
    assert "window.SilvanApp.tags" in page
    assert "'SilvanApp', { value: Object.freeze({ tags: 1 }) }" in (root / "windows/app/PageScripts.cs").read_text(encoding="utf-8")


def _two_products():
    with get_sessionmaker("main")() as db:
        sid = db.execute(select(Shop.id).order_by(Shop.id)).scalars().first()
        found = db.execute(select(Product).where(Product.sku.in_(["TAG-A", "TAG-B"])).order_by(Product.sku)).scalars().all()
        if not found:
            found = [Product(sku="TAG-A", name="First frame", price=100, tax_rate=0.05),
                     Product(sku="TAG-B", name="Second frame", price=200, tax_rate=0.05)]
            db.add_all(found)
            db.commit()
        return sid, json.dumps([{"id": found[0].id, "copies": 2}, {"id": found[1].id, "copies": 1}])


def test_preview_pages_through_tags_and_sheets():
    c = _client()
    sid, items = _two_products()

    def page(n, layout="tag"):
        r = c.post("/inventory/labels/sheets", data={"shop_id": sid, "items": items, "layout": layout,
                                                     "preview": "1", "page": n, "start": "1"})
        assert r.status_code == 200 and "window.print" not in r.text
        return r.text
    for n, shown, hidden in ((1, "FIRST FRAME", "SECOND FRAME"), (3, "SECOND FRAME", "FIRST FRAME")):
        words = re.search(r"aria-label='([^']*)'", page(n)).group(1)
        assert shown in words and hidden not in words
    assert page(1).count("class='tag now'") == 1 and page(1).count("class='tag other'") == 1
    assert page(99)                                             # past the end: nothing breaks
    assert page(1, "3x10").count("<svg") == 3 and page(2, "3x10").count("class='sheet'") == 1
    r = c.post("/inventory/labels/sheets", data={"shop_id": sid, "items": items, "layout": "tag"})
    assert r.headers["content-type"] == "application/pdf"
    _check_pdf(r.content, 3)
    assert r.content.count(b"/Subtype /Form") == 2


def test_the_app_is_given_a_job_in_its_printers_dots():
    c = _client()
    sid, items = _two_products()
    job = c.post("/inventory/labels/tags", data={"shop_id": sid, "items": items}).json()
    assert [t["copies"] for t in job["tags"]] == [2, 1] and (job["dpi"], job["wide"], job["high"]) == (203, 680, 94)
    assert _unpack(job, 0).tobytes() != _unpack(job, 1).tobytes()
    fine = c.post("/inventory/labels/tags", data={"shop_id": sid, "items": items, "dpi": "300"}).json()
    assert (fine["dpi"], fine["wide"], fine["high"]) == (300, 1004, 139)
    # a printer that says something odd gets the usual dots, and the app stretches them
    assert c.post("/inventory/labels/tags", data={"shop_id": sid, "items": items, "dpi": "2400"}).json()["dpi"] == 203
    assert c.post("/inventory/labels/tags", data={"shop_id": sid, "items": "nonsense"}).status_code == 400
    trial = c.get("/inventory/labels/trial", params={"shop": sid, "dpi": 203}).json()
    page = c.get("/inventory/labels/trial", params={"shop": sid, "out": "print"}).content
    _check_pdf(page, 1)
    x0, y0, x1, y1 = _unpack(trial).getbbox()
    assert (x0, x1) == (round(1.6 * 8), round(53.6 * 8)) and (y0, y1) == (8, 86)      # 1 mm inside the sticker's edges
    cashier = _client("cashier", "Counter#Sale7")
    for r in (cashier.post("/inventory/labels/tags", data={"shop_id": sid, "items": items}, follow_redirects=False),
              cashier.get("/inventory/labels/trial", follow_redirects=False)):
        assert r.status_code in (303, 307, 403) and "dots" not in r.text


def test_tag_settings_are_saved_from_the_form():
    c = _client()
    r = c.post("/inventory/labels/settings", data={
        "shop": "0", "layout": "tag", "has_tag": "1", "tag_w": "90", "tag_left": "2", "tag_body": "60", "tag_tail": "50",
        "tag_h": "12", "tag_side": "left", "tag_front": ["price"]}, follow_redirects=False)
    assert r.status_code == 303
    with get_sessionmaker("main")() as db:
        s, _ = labels.load(db, None)
        assert (s["layout"], s["tag_side"], s["tag_front"], s["tag_back"]) == ("tag", "left", ["price"], [])
        # the tail cannot be longer than the paper beside the sticker
        assert [s[k] for k in ("tag_w", "tag_left", "tag_body", "tag_tail", "tag_h")] == [90, 2, 60, 28, 12]
        db.query(LabelSetting).delete()
        db.commit()
    d = c.post("/inventory/labels/settings/preview", data={"shop": "0", "layout": "tag"}).json()
    assert d["tag"] and "Out of the printer" in d["html"] and d["size"] == "85 × 11.8 mm"
    page = c.get("/inventory/labels/settings").text
    assert all(f'name="{k}"' in page for k in labels.STICKER)


def test_sizes_saved_before_the_sticker_was_measured_are_put_right():
    """Until 2.24.1 they described the page, and staff tuned them in search of the sticker."""
    old = {"layout": "tag", "tag_w": 104, "tag_h": 30, "tag_tail": 5, "tag_side": "left", "offset_x": 9.5, "offset_y": -2,
           "tag_text": 8, "tag_front": ["price"], "shop_name": "Silvan"}
    with get_sessionmaker("main")() as db:
        db.add(LabelSetting(shop_id=None, data=json.dumps(old)))
        db.flush()
        s, _ = labels.load(db, None)
        db.rollback()
    assert {k: s[k] for k in labels.STICKER} == labels.STICKER
    assert (s["tag_text"], s["tag_front"], s["shop_name"]) == (8.0, ["price"], "Silvan")
    # moving A4 labels does not move tags: that is kept with the printer
    tag, _ = _tag()
    assert tags.picture(tag, s).tobytes() == tags.picture(tag, s | {"offset_x": 0.0, "offset_y": 0.0}).tobytes()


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
    assert _texts(tag, "front") == ["STYLO OPTICS", "TAG FRAMES · BLUE", "01005969", "₹ 2,380.00"]
    assert _texts(tag, "back") == ["F-5969 · TR SQR", "1560", "BLACK", "SQUARE FULL RIM"]
    assert not tag["notes"]
