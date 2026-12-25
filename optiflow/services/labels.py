"""Barcode labels: Code 128 / EAN-13 encoding, per-shop label settings and A4 sheet layout.

Settings live in label_settings: one row with shop_id NULL is the company
default, and a shop may keep its own row that replaces it. Barcodes are drawn
as SVG on the server, so the preview and the printed sheet come from the same
code and print sharp at any size.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import LabelSetting

PAGE_W, PAGE_H = 210.0, 297.0   # A4, mm
PAD = 1.5                       # inside each label, mm
PT_MM = 0.3528                  # 1 pt in mm

# ------------------------------------------------------------------ Code 128
# Bar/space widths of every Code 128 symbol, 0-105, then STOP (106).
_C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 "
    "221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 "
    "221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
    "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 "
    "231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 "
    "231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 "
    "112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 "
    "114131 311141 411131 211412 211214 211232 2331112"
).split()
START_B, START_C, CODE_B, STOP = 104, 105, 100, 106


def code128_values(text: str) -> list[int]:
    """Symbol values for text, START to STOP, check symbol included.
    All-digit codes use set C (two digits per symbol, so item codes stay short)."""
    if not text:
        raise ValueError("nothing to encode")
    if any(not 32 <= ord(c) <= 126 for c in text):
        raise ValueError("Code 128 takes plain letters, digits and symbols only")
    if text.isdigit() and len(text) >= 2:
        even = len(text) - len(text) % 2
        data = [START_C] + [int(text[i:i + 2]) for i in range(0, even, 2)]
        if even < len(text):
            data += [CODE_B, ord(text[-1]) - 32]
    else:
        data = [START_B] + [ord(c) - 32 for c in text]
    check = (data[0] + sum(i * v for i, v in enumerate(data[1:], 1))) % 103
    return data + [check, STOP]


def code128_modules(text: str) -> str:
    """'1' = bar module, '0' = space module."""
    out = []
    for v in code128_values(text):
        for n, w in enumerate(_C128[v]):
            out.append(("1" if n % 2 == 0 else "0") * int(w))
    return "".join(out)


# ------------------------------------------------------------------ EAN-13
_EAN_L = "0001101 0011001 0010011 0111101 0100011 0110001 0101111 0111011 0110111 0001011".split()
_EAN_G = "0100111 0110011 0011011 0100001 0011101 0111001 0000101 0010001 0001001 0010111".split()
_EAN_R = "1110010 1100110 1101100 1000010 1011100 1001110 1010000 1000100 1001000 1110100".split()
_EAN_PARITY = "LLLLLL LLGLGG LLGGLG LLGGGL LGLLGG LGGLLG LGGGLL LGLGLG LGLGGL LGGLGL".split()


def ean13_check(twelve: str) -> int:
    return (10 - sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(twelve)) % 10) % 10


def ean13_ok(code: str) -> bool:
    return len(code) == 13 and code.isdigit() and ean13_check(code[:12]) == int(code[12])


def ean13_modules(code: str) -> str:
    if not ean13_ok(code):
        raise ValueError(f"{code} is not a valid EAN-13 number")
    parity = _EAN_PARITY[int(code[0])]
    left = "".join((_EAN_L if p == "L" else _EAN_G)[int(d)] for p, d in zip(parity, code[1:7]))
    right = "".join(_EAN_R[int(d)] for d in code[7:])
    return "101" + left + "01010" + right + "101"


def encode(value: str, symbology: str) -> tuple[str, str]:
    """(modules, symbology actually used). EAN-13 only fits valid 13-digit
    numbers; anything else is printed as Code 128 so every label scans."""
    if symbology == "ean13" and ean13_ok(value):
        return ean13_modules(value), "ean13"
    return code128_modules(value), "code128"


def svg(modules: str, width_mm: float, height_mm: float) -> str:
    """One path of bars; stretches to the size given, bars stay crisp."""
    d, x, n = [], 0, len(modules)
    while x < n:
        if modules[x] == "1":
            w = 1
            while x + w < n and modules[x + w] == "1":
                w += 1
            d.append(f"M{x} 0h{w}v100h-{w}z")
            x += w
        else:
            x += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} 100" preserveAspectRatio="none" '
            f'shape-rendering="crispEdges" style="width:{width_mm:.2f}mm;height:{height_mm:.2f}mm;display:block">'
            f'<path d="{"".join(d)}" fill="#000"/></svg>')


# ------------------------------------------------------------------ settings
FIELDS = [  # key, label, hint — printed in this order (barcode goes after product_code)
    ("shop_name", "Shop name", "Your company name"),
    ("branch_name", "Branch name", "The shop the label is printed for"),
    ("brand", "Brand", ""),
    ("product_name", "Product name", ""),
    ("product_type", "Product type", "Frames, Sunglasses, …"),
    ("product_code", "Product code", "e.g. 101417"),
    ("price", "Amount / retail price", "Price with tax"),
    ("hsn", "HSN code", ""),
    ("size", "Frame size", "From the product's size"),
    ("colour", "Colour", ""),
]
ABOVE = ("shop_name", "branch_name", "brand", "product_name", "product_type", "product_code")
FONTS = {  # key: (name, the same for a web page). The files are in services/dots.py; all are used in bold
    "arial": ("Arial", "Arial,Helvetica,sans-serif"),
    "tahoma": ("Tahoma", "Tahoma,Arial,sans-serif"),
    "verdana": ("Verdana", "Verdana,Arial,sans-serif"),
    "trebuchet": ("Trebuchet MS", "'Trebuchet MS',Arial,sans-serif"),
    "impact": ("Impact (extra thick)", "Impact,'Arial Black',sans-serif"),
    "times": ("Times New Roman", "'Times New Roman',Times,serif"),
    "courier": ("Courier New (typewriter)", "'Courier New',Courier,monospace"),
}
PRICE_PREFIXES = ["₹", "Rs.", "INR", "MRP ₹", ""]

PRESETS = {  # standard A4 label sheets
    "3x10": {"name": "3 × 10", "cols": 3, "rows": 10, "label_w": 63.5, "label_h": 25.4, "gap_x": 2.5, "gap_y": 0.0},
    "3x8": {"name": "3 × 8", "cols": 3, "rows": 8, "label_w": 63.5, "label_h": 33.9, "gap_x": 2.5, "gap_y": 0.0},
    "3x7": {"name": "3 × 7", "cols": 3, "rows": 7, "label_w": 63.5, "label_h": 38.1, "gap_x": 2.5, "gap_y": 0.0},
    "2x7": {"name": "2 × 7", "cols": 2, "rows": 7, "label_w": 99.1, "label_h": 38.1, "gap_x": 2.5, "gap_y": 0.0},
    "4x12": {"name": "4 × 12", "cols": 4, "rows": 12, "label_w": 48.5, "label_h": 21.2, "gap_x": 0.0, "gap_y": 0.0},
    "5x13": {"name": "5 × 13", "cols": 5, "rows": 13, "label_w": 38.1, "label_h": 21.2, "gap_x": 2.5, "gap_y": 0.0},
}

# the sticker of a label printer (services/tags.py), as measured on the shops' roll: the width of its backing
# paper, how far in from the page's edge the sticker starts, its two printable halves, tail and height.
# The printer centres the page on its print head and not on the paper: tags of theirs started between
# 0 and 1.1 mm in, so 0.6 is never further off than that by half a millimetre.
STICKER = {"tag_w": 85.0, "tag_left": 0.6, "tag_body": 54.0, "tag_tail": 27.0, "tag_h": 11.8, "tag_side": "right"}
TAG_DEFAULTS = {
    **STICKER, "tag_text": 7.0, "tag_dpi": 203,
    "tag_front": ["shop_name", "product_type", "vendor", "price"],
    "tag_back": ["brand", "product_code", "subcategory", "model", "colour", "product_name"],
}

DEFAULTS = {
    "font": "arial", "symbology": "code128", "bar_height": 10.0, "bar_width": 0.33, "show_number": True,
    "fields": ["product_code", "price"], "shop_name": "", "price_prefix": "₹", "extra_line": "",
    "text_size": 8.0, "layout": "tag", **{k: v for k, v in PRESETS["3x10"].items() if k != "name"},
    "offset_x": 0.0, "offset_y": 0.0, **TAG_DEFAULTS,
}
_LIMITS = {"bar_height": (3, 60), "bar_width": (0.15, 1.0), "text_size": (5, 16), "cols": (1, 10),
           "rows": (1, 40), "label_w": (15, 200), "label_h": (8, 280), "gap_x": (0, 20), "gap_y": (0, 20),
           "offset_x": (-10, 10), "offset_y": (-10, 10),
           "tag_w": (40, 120), "tag_left": (0, 60), "tag_body": (30, 110), "tag_tail": (0, 80),
           "tag_h": (8, 50), "tag_text": (5, 12)}


def clean(raw: dict) -> dict:
    """Settings from a form (or stored JSON): known keys only, numbers kept in range."""
    out = dict(DEFAULTS)
    get = raw.get
    out["font"] = get("font") if get("font") in FONTS else DEFAULTS["font"]
    out["symbology"] = get("symbology") if get("symbology") in ("code128", "ean13") else "code128"
    # a key that is missing keeps its default; a form sends both keys explicitly
    sn = get("show_number", DEFAULTS["show_number"])
    out["show_number"] = sn if isinstance(sn, bool) else str(sn).lower() in ("1", "on", "true", "yes")
    fields = get("fields", DEFAULTS["fields"])
    if isinstance(fields, str):
        fields = [fields]
    out["fields"] = [k for k, *_ in FIELDS if k in (fields or [])]
    out["shop_name"] = str(get("shop_name") or "").strip()[:60]
    out["extra_line"] = str(get("extra_line") or "").strip()[:60]
    pp = get("price_prefix")
    out["price_prefix"] = pp if pp in PRICE_PREFIXES else DEFAULTS["price_prefix"]
    layout = get("layout")
    out["layout"] = layout if layout in PRESETS or layout in ("custom", "tag") else DEFAULTS["layout"]
    for k, (lo, hi) in _LIMITS.items():
        try:
            v = float(get(k, DEFAULTS[k]))
            v = DEFAULTS[k] if math.isnan(v) else v
        except (TypeError, ValueError):
            v = DEFAULTS[k]
        out[k] = round(min(max(v, lo), hi), 2)
    if out["layout"] in PRESETS:
        out.update({k: v for k, v in PRESETS[out["layout"]].items() if k != "name"})
    out["cols"], out["rows"] = int(out["cols"]), int(out["rows"])
    from .tags import KEYS
    # the sticker lies on its paper
    out["tag_body"] = min(out["tag_body"], out["tag_w"])
    out["tag_left"] = round(min(out["tag_left"], out["tag_w"] - out["tag_body"]), 2)
    out["tag_tail"] = round(min(out["tag_tail"], out["tag_w"] - out["tag_body"] - out["tag_left"]), 2)
    out["tag_side"] = "left" if get("tag_side") == "left" else "right"
    out["tag_dpi"] = 300 if str(get("tag_dpi")) == "300" else 203
    for side in ("tag_front", "tag_back"):
        picked = get(side, TAG_DEFAULTS[side])
        picked = [picked] if isinstance(picked, str) else (picked or [])
        out[side] = [k for k in KEYS if k in picked]
    return out


def _stored(row: LabelSetting) -> dict:
    """Saved settings. Until 2.24.1 the sizes described the page and not the sticker on it, so tags printed
    beside the stickers: sizes saved then, tuned or not, give way to the measured ones. What prints stays."""
    raw = json.loads(row.data or "{}")
    if "tag_left" not in raw:
        raw = {k: v for k, v in raw.items() if k not in STICKER}
    return clean(raw)


def _row(db: Session, shop_id: int | None) -> LabelSetting | None:
    cond = LabelSetting.shop_id.is_(None) if shop_id is None else LabelSetting.shop_id == shop_id
    return db.execute(select(LabelSetting).where(cond).order_by(LabelSetting.id)).scalars().first()


def load(db: Session, shop_id: int | None) -> tuple[dict, str]:
    """(settings, where they come from: 'shop', 'company' or 'default')."""
    for sid, source in ((shop_id, "shop"), (None, "company")):
        if source == "shop" and shop_id is None:
            continue
        row = _row(db, sid)
        if row:
            try:
                return _stored(row), source
            except ValueError:
                pass
    return clean({}), "default"


def save(db: Session, shop_id: int | None, raw: dict) -> dict:
    data = clean(raw)
    row = _row(db, shop_id)
    if row is None:
        row = LabelSetting(shop_id=shop_id)
        db.add(row)
    row.data = json.dumps(data, ensure_ascii=False)
    row.updated_at = datetime.utcnow()
    db.flush()
    return data


def reset(db: Session, shop_id: int) -> None:
    """A shop goes back to the company default."""
    row = _row(db, shop_id)
    if row:
        db.delete(row)
        db.flush()


# ------------------------------------------------------------------ layout
def fit(s: dict) -> dict:
    """Where labels sit on A4. Fewer rows/columns than asked if they do not fit."""
    if s["layout"] == "tag":        # one sticker is one page
        return {"cols": 1, "rows": 1, "per_sheet": 1, "adjusted": False}
    w, h, gx, gy = s["label_w"], s["label_h"], s["gap_x"], s["gap_y"]
    cols = min(s["cols"], max(1, int((PAGE_W + gx + 0.01) // (w + gx))))
    rows = min(s["rows"], max(1, int((PAGE_H + gy + 0.01) // (h + gy))))
    used_w, used_h = cols * w + (cols - 1) * gx, rows * h + (rows - 1) * gy
    return {"cols": cols, "rows": rows, "per_sheet": cols * rows, "w": w, "h": h, "gx": gx, "gy": gy,
            "left": max(0.0, (PAGE_W - used_w) / 2) + s["offset_x"],
            "top": max(0.0, (PAGE_H - used_h) / 2) + s["offset_y"],
            "adjusted": (cols, rows) != (s["cols"], s["rows"])}


def _money(v: float) -> str:
    from .india import group
    return group(v)


def values_of(product, s: dict, *, company: str, branch: str) -> dict[str, str]:
    """What each field prints for this product."""
    cat = getattr(product, "category", None)
    brand = getattr(product, "brand", None)
    return {
        "shop_name": s["shop_name"] or company, "branch_name": branch,
        "brand": brand.name if brand else "", "product_name": product.name or "",
        "product_type": cat.name if cat else (product.kind or "").replace("_", " ").title(),
        "product_code": product.sku or "",
        "price": f"{s['price_prefix']} {_money(product.price or 0)}".strip(),
        "hsn": f"HSN {product.hsn_code}" if product.hsn_code else "", "size": product.size or "",
        "colour": product.colour or "", "model": getattr(product, "model", "") or "",
    }


def label(product, s: dict, *, company: str, branch: str, value: str | None = None) -> dict:
    """Text lines and barcode for one product's label, sized to the label.
    value: the code in the bars (a shop's barcode, see services/barcodes.py)."""
    value = (value if value is not None else (product.barcode or product.sku or "")).strip()
    modules, used = encode(value, s["symbology"])
    quiet = 0 if used == "ean13" else 10           # Code 128 wants 10 blank modules each side
    inner_w = s["label_w"] - 2 * PAD
    module = min(s["bar_width"], inner_w / (len(modules) + 2 * quiet))
    pt = s["text_size"]
    line_mm = pt * PT_MM * 1.15
    values = values_of(product, s, company=company, branch=branch)
    above = [values[k] for k in s["fields"] if k in ABOVE and values[k]
             # the number under the bars already says it
             and not (k == "product_code" and s["show_number"] and values[k] == value)]
    below = []
    if "price" in s["fields"]:
        below.append(("price", values["price"]))
    small = " · ".join(values[k] for k in ("hsn", "size", "colour") if k in s["fields"] and values[k])
    if small:
        below.append(("small", small))
    if s["extra_line"]:
        below.append(("small", s["extra_line"]))
    text_h = (len(above) + len(below) + (1 if s["show_number"] else 0)) * line_mm + (0.3 * line_mm if below else 0)
    bar_h = round(min(s["bar_height"], s["label_h"] - 2 * PAD - text_h), 2)
    notes = []
    if module < s["bar_width"] - 1e-9:
        notes.append(f"bars narrowed to {module:.2f} mm to fit the label width")
    if module < 0.19:
        notes.append("bars this thin may not scan: use a wider label or fewer characters")
    if bar_h < 4:
        notes.append("too many lines for this label height: the barcode is too short to scan")
    return {"value": value, "symbology": used, "above": above, "below": below,
            "number": value if s["show_number"] else "", "pt": pt, "line_mm": line_mm,
            "svg": svg(modules, module * len(modules), max(bar_h, 1.0)), "notes": notes}


def sheets_html(items: list[tuple], s: dict, *, start: int = 1, auto_print: bool = False,
                only_page: int = 0, title: str = "Barcode labels") -> str:
    """A4 pages of labels. items: [(label dict, copies)]; start skips used
    places on a part-used sheet (1 = first label). only_page: just that sheet,
    for the preview."""
    g = fit(s)
    cells = [None] * (max(1, start) - 1)
    for lab, copies in items:
        cells += [lab] * max(0, int(copies))
    pages = [cells[i:i + g["per_sheet"]] for i in range(0, max(len(cells), 1), g["per_sheet"])]
    if only_page:
        only_page = min(only_page, len(pages))
        pages = [pages[only_page - 1]]
    out = [f"<!doctype html><html><head><meta charset='utf-8'><title>{escape(title)}</title><style>"
           "@page{size:A4;margin:0}html,body{margin:0;padding:0}"
           f"body{{font-family:{FONTS[s['font']][1]};color:#000;-webkit-print-color-adjust:exact;print-color-adjust:exact}}"
           ".sheet{position:relative;width:210mm;height:297mm;overflow:hidden;background:#fff;page-break-after:always;break-after:page}"
           ".sheet:last-child{page-break-after:auto;break-after:auto}"
           f".lbl{{position:absolute;width:{g['w']}mm;height:{g['h']}mm;box-sizing:border-box;padding:{PAD}mm;"
           "display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;text-align:center}"
           ".lbl .t{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}"
           ".lbl .price{font-weight:700}"
           "@media screen{body{background:#e9e6e0}.sheet{margin:8mm auto;box-shadow:0 2px 10px rgba(0,0,0,.15)}"
           ".lbl{outline:0.2mm dashed #d0ccc4}.lbl.empty{background:repeating-linear-gradient(45deg,#f6f4f0,#f6f4f0 2mm,#fff 2mm,#fff 4mm)}}"
           + ("@media screen{body{background:#fff}.sheet{margin:0;box-shadow:none}}" if only_page else "")
           + "</style></head><body>"]
    for page in pages:
        out.append("<div class='sheet'>")
        for i in range(g["per_sheet"]):
            r, c = divmod(i, g["cols"])
            x, y = g["left"] + c * (g["w"] + g["gx"]), g["top"] + r * (g["h"] + g["gy"])
            lab = page[i] if i < len(page) else None
            pos = f"left:{x:.2f}mm;top:{y:.2f}mm"
            if lab is None:
                if i < len(page) or (only_page == 1 and i < start - 1):
                    out.append(f"<div class='lbl empty' style='{pos}'></div>")
                continue
            out.append(f"<div class='lbl' style='{pos};font-size:{lab['pt']}pt;line-height:{lab['line_mm']:.2f}mm'>")
            out.append(label_inner(lab))
            out.append("</div>")
        out.append("</div>")
    if auto_print:
        out.append("<script>window.addEventListener('load',()=>setTimeout(()=>window.print(),300))</script>")
    out.append("</body></html>")
    return "".join(out)


def label_inner(lab: dict) -> str:
    parts = [f"<div class='t'>{escape(t)}</div>" for t in lab["above"]]
    parts.append(lab["svg"])
    if lab["number"]:
        parts.append(f"<div class='t' style='font-size:.85em;letter-spacing:.05em'>{escape(lab['number'])}</div>")
    for kind, t in lab["below"]:
        if kind == "price":
            parts.append(f"<div class='t price' style='font-size:1.15em'>{escape(t)}</div>")
        else:
            parts.append(f"<div class='t' style='font-size:.85em'>{escape(t)}</div>")
    return "".join(parts)


def single_label_html(lab: dict, s: dict, zoom: float = 3.0) -> str:
    """One label at real size, magnified on screen for the settings preview."""
    return ("<!doctype html><html><head><meta charset='utf-8'><style>"
            f"html,body{{margin:0;background:transparent;font-family:{FONTS[s['font']][1]};color:#000}}"
            f"body{{zoom:{zoom};display:flex;justify-content:center;padding:2mm}}"
            f".lbl{{width:{s['label_w']}mm;height:{s['label_h']}mm;box-sizing:border-box;padding:{PAD}mm;background:#fff;"
            "display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;text-align:center;"
            "box-shadow:0 0 0 .3mm #cfcac1,0 1mm 3mm rgba(0,0,0,.12);border-radius:.8mm}"
            ".lbl .t{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}.lbl .price{font-weight:700}"
            f"</style></head><body><div class='lbl' style='font-size:{lab['pt']}pt;line-height:{lab['line_mm']:.2f}mm'>"
            f"{label_inner(lab)}</div></body></html>")
