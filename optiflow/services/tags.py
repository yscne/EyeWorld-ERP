"""Fold-over tags for a label printer: one sticker per item, a front and a back.

Sizes, fields and fonts follow the design the shops printed with before
(BarcodePrintTag.repx): an 85 x 12.2 mm page, 54 mm to print on and a 31 mm
tail on the right. The 54 mm part folds in the middle (glue inside) into a
27 mm tag with the tail round the frame's temple. The sticker lies across the
roll, so one item is one printed page and front and back print together:

    tail on the left:   ----[ front | back ]
    tail on the right:      [ front | back ]----

Both halves read the same way up and the front is always the left one. Folded,
the front then has the tail on its left and the back has it on its right,
whichever way the roll is wound.

Print and preview use the same drawing (`_face`), so what is shown is what prints.
"""
from __future__ import annotations

import math
from html import escape

from .labels import PT_MM, encode, svg, values_of

PAD_X, PAD_Y = 1.2, 0.8         # kept clear at the edges of each half, mm
ROLL_GAP = 3.0                  # between two stickers on the roll, mm
TAIL_H = 1.8
QUIET = 10                      # blank modules Code 128 wants on each side
MIN_PT = 5.0
VIEW_W = 92.0                  # the preview is drawn this wide, mm

FIELDS = [("shop_name", "Shop name"), ("branch_name", "Branch name"), ("brand", "Brand"),
          ("product_name", "Product name"), ("product_type", "Product type"), ("subcategory", "Subcategory"), ("vendor", "Supplier code"), ("model", "Model"),
          ("colour", "Colour"), ("size", "Frame size"), ("product_code", "Product code"),
          ("hsn", "HSN code"), ("price", "Amount / retail price")]
KEYS = [k for k, _ in FIELDS]
ROWS = [("shop_name",), ("branch_name",), ("brand",), ("product_type", "product_code", "subcategory", "vendor"),
        ("model",), ("colour", "size"), ("product_name",), ("hsn",)]       # what shares a line, top to bottom
HEADS = ("shop_name", "branch_name", "brand")                              # in the larger type
NARROW = 0.82                   # Arial Narrow against Arial
LINE = 0.96                     # line height: the tag is all capitals and digits high
BACK_ROWS = 5


def _width(text: str, pt: float, bold: bool = True) -> float:
    """mm the text takes in Arial Narrow."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    plain = "".join(c if ord(c) < 256 else "0" for c in text)      # the rupee sign is as wide as a digit
    return stringWidth(plain, "Helvetica-Bold" if bold else "Helvetica", pt) * PT_MM * NARROW


def _cut(text: str, pt: float, room: float) -> str:
    if _width(text, pt) <= room:
        return text
    while text and _width(text + "…", pt) > room:
        text = text[:-1]
    return text.rstrip() + "…"


def _line(text: str, pt: float, room: float) -> tuple[str, float]:
    """The text, smaller if it has to be, cut only when that is not enough."""
    w = _width(text, pt)
    if w > room:
        pt = max(min(pt, MIN_PT), math.floor(pt * room / w * 10) / 10)
    return _cut(text, pt, room), pt


def _two_lines(text: str, pt: float, room: float) -> list[str]:
    """Break a long name between words, onto two lines at most."""
    if _width(text, pt) <= room:
        return [text]
    words, first = text.split(), ""
    while words and _width((first + " " + words[0]).strip(), pt) <= room:
        first = (first + " " + words.pop(0)).strip()
    return [first, " ".join(words)] if first and words else [text]


def _lines(fields, values: dict) -> list[tuple[str, str]]:
    joined = [(row[0], " · ".join(values[k] for k in row if k in fields and values[k])) for row in ROWS]
    return [(k, t) for k, t in joined if t]


def _values(product, s: dict, company: str, branch: str, vendor: str) -> dict[str, str]:
    """The label fields, the supplier's code, and a category under another one
    as type + subcategory."""
    from sqlalchemy.orm import object_session
    v = values_of(product, s, company=company, branch=branch) | {"vendor": vendor, "subcategory": ""}
    cat = getattr(product, "category", None)
    db = object_session(cat) if cat and cat.parent_id else None
    parent = db.get(type(cat), cat.parent_id) if db else None
    if parent:
        v.update(product_type=parent.name, subcategory=cat.name)
    return v


def vendor_codes(db, product_ids) -> dict[int, str]:
    """The supplier each product last came from."""
    from sqlalchemy import select
    from ..models import GRN, GRNLine, Supplier
    q = (select(GRNLine.product_id, Supplier.code).join(GRN, GRN.id == GRNLine.grn_id)
         .join(Supplier, Supplier.id == GRN.supplier_id).where(GRNLine.product_id.in_(list(product_ids) or [0]))
         .order_by(GRN.received_date, GRN.id))
    return {pid: code or "" for pid, code in db.execute(q)}


def half(s: dict) -> float:
    return (s["tag_w"] - s["tag_tail"]) / 2


def build(product, s: dict, *, company: str, branch: str, value: str, vendor: str = "") -> dict:
    """The front and back of one item's tag."""
    v = _values(product, s, company, branch, vendor)
    value = value.strip()
    w, h, pt = half(s), s["tag_h"], s["tag_text"]
    room, tall = w - 2 * PAD_X, h - 2 * PAD_Y
    notes = []

    # ---- front: lines, bars, then the number on the left and the price on the right
    front_fields = [k for k in s["tag_front"] if not (k == "product_code" and v[k] == value)]
    top = _lines(front_fields, v)
    price = v["price"] if "price" in s["tag_front"] else ""
    modules, used = encode(value, "code128")
    dot = 0.125 if s["tag_dpi"] == 203 else 25.4 / s["tag_dpi"]         # a 203 dpi printer has 8 dots/mm
    # bars a whole number of printer dots wide stay even, so they scan
    widest = min(s["bar_width"], room / len(modules), w / (len(modules) + 2 * QUIET))
    dots = max(1, int(widest / dot + 1e-6))
    bar_w = dots * dot * len(modules)
    if bar_w > room:
        notes.append("the code is too long for this tag: use a shorter code or a wider tag")
    elif dots * dot < 0.19:
        notes.append("bars this thin may not scan: use a shorter code or a wider tag")

    def sized(k, size):
        return size if k in HEADS else size - 2

    def need(size):     # the lines and the number + price line, as tall as they are drawn
        return (sum(sized(k, size) for k, _ in top) + size + 0.5) * PT_MM * LINE + 0.4
    fpt = pt
    while fpt > MIN_PT and tall - need(fpt) < 4:
        fpt = round(fpt - 0.25, 2)
    bar_h = round(min(s["bar_height"], tall - need(fpt)), 2)
    if bar_h < 4:
        notes.append("too many lines on the front: the barcode is too short to scan")
    front = {"lines": [_line(t, sized(k, fpt), room) for k, t in top],
             "svg": svg(modules, bar_w, max(bar_h, 1.0)), "bar_w": bar_w, "pt": fpt}
    if price:
        # the price is never cut: the number gives way
        front["price"] = _line(price, fpt + 0.5, room * (0.62 if s["show_number"] else 1))
        left = room - _width(*front["price"]) - 1
    else:
        left = room
    front["number"] = _line(value, fpt, left) if s["show_number"] else None

    # ---- back: what the item is
    back_lines = _lines(s["tag_back"], v)
    spare = BACK_ROWS - len(back_lines) - bool(s["extra_line"])
    rows = []
    for k, t in back_lines:
        rows += [(k, x) for x in _two_lines(t, pt - 1, room)] if k == "product_name" and spare > 0 else [(k, t)]
    if s["extra_line"]:
        rows.append(("extra", s["extra_line"]))

    def back_h(size):
        return sum(size if k in HEADS else size - 1 for k, _ in rows) * PT_MM * LINE * 1.04
    bpt = pt
    while bpt > MIN_PT and back_h(bpt) > tall:
        bpt = round(bpt - 0.25, 2)
    if back_h(bpt) > tall:
        notes.append("too many lines on the back: some are left out")
        while back_h(bpt) > tall:
            rows.pop()
    back = {"lines": [_line(t, bpt if k in HEADS else bpt - 1, room) for k, t in rows], "pt": bpt}
    if any(t.endswith("…") for t, _ in front["lines"] + back["lines"]):
        notes.append("a long line is cut to fit")
    return {"value": value, "symbology": used, "front": front, "back": back, "notes": notes}


# ------------------------------------------------------------------ drawing
def _text(line: tuple[str, float], cls: str = "t") -> str:
    return f"<div class='{cls}' style='font-size:{line[1]:.2f}pt'><span>{escape(line[0])}</span></div>"


# Sizes are worked out for Arial Narrow. A computer without it draws wider
# letters: squeeze those lines to the width they were planned for.
_FIT = ("<script>document.querySelectorAll('.half').forEach(h=>{const room=h.clientWidth*.92;"
        "h.querySelectorAll('.t span').forEach(e=>{const k=room/e.offsetWidth;"
        "if(k<1)e.style.transform='scaleX('+k+')'});"
        "const f=h.querySelector('.foot');if(!f)return;const n=[...f.querySelectorAll('span')];"
        "const k=(room-4)/n.reduce((a,e)=>a+e.offsetWidth,0);"
        "if(k<1)n.forEach(e=>{const w=e.offsetWidth;e.parentNode.style.width=w*k+'px';"
        "e.style.transformOrigin='0 50%';e.style.transform='scaleX('+k+')'})})</script>")


def _face(tag: dict, side: str, s: dict, x: float = 0.0) -> str:
    """One printed half, x mm from the left."""
    f = tag[side]
    out = [f"<div class='half {side}' style='left:{x:.3f}mm'>"]
    out += [_text(ln) for ln in f["lines"]]
    if side == "front":
        # start the bars on a whole dot
        left = round((half(s) - f["bar_w"]) / 2 * 8) / 8
        out.append(f"<div class='bars' style='margin-left:{max(left, 0):.3f}mm'>{f['svg']}</div>")
        if f["number"] or f.get("price"):
            out.append("<div class='foot'>" + (_text(f["number"], "n") if f["number"] else "<i></i>")
                       + (_text(f["price"], "n price") if f.get("price") else "") + "</div>")
    return "".join(out) + "</div>"


def _printed(tag: dict, s: dict) -> str:
    x = (s["tag_tail"] if s["tag_side"] == "left" else 0.0)
    return (f"<div class='ink' style='left:{s['offset_x']:.2f}mm;top:{s['offset_y']:.2f}mm'>"
            f"{_face(tag, 'front', s, x)}{_face(tag, 'back', s, x + half(s))}</div>")


def _css(s: dict) -> str:
    return (
        "html,body{margin:0;padding:0}*{box-sizing:border-box}"
        "body{font-family:'Arial Narrow','Liberation Sans Narrow',Arial,sans-serif;font-weight:700;color:#000;"
        "-webkit-print-color-adjust:exact;print-color-adjust:exact}"
        f".tag{{position:relative;width:{s['tag_w']}mm;height:{s['tag_h']}mm;overflow:hidden}}"
        f".ink{{position:absolute;width:{s['tag_w']}mm;height:{s['tag_h']}mm}}"
        f".half{{position:absolute;top:0;width:{half(s)}mm;height:{s['tag_h']}mm;padding:{PAD_Y}mm 0;overflow:hidden;"
        "display:flex;flex-direction:column;justify-content:center;text-align:center}"
        f".t{{white-space:nowrap;line-height:{LINE};flex:none}}.back .t{{line-height:{LINE * 1.04:.3f}}}"
        ".t span,.n span{display:inline-block}"
        ".bars{margin-top:.2mm;margin-bottom:.2mm;flex:none}"
        f".foot{{display:flex;justify-content:space-between;align-items:baseline;padding:0 {PAD_X}mm;line-height:{LINE};flex:none}}"
        ".n{white-space:nowrap}")


def _turned(s: dict) -> tuple[float, float, str]:
    """Page width and height, and the CSS that turns the sticker on it, for a
    driver that still turns the page itself. The preview always shows the
    sticker the right way."""
    w, h = s["tag_w"], s["tag_h"]
    if s["tag_turn"] == 90:
        return h, w, f"translate({h:g}mm,0) rotate(90deg)"
    if s["tag_turn"] == 270:
        return h, w, f"translate(0,{w:g}mm) rotate(-90deg)"
    if s["tag_turn"] == 180:
        return w, h, f"translate({w:g}mm,{h:g}mm) rotate(180deg)"
    return w, h, "none"


def print_html(items: list[tuple], s: dict, *, auto_print: bool = False, title: str = "Barcode tags") -> str:
    """One page for every tag. items: [(tag, copies)]

    A page size that is wider than tall makes Chrome and Edge print landscape:
    the driver then turns every tag a quarter and runs it along the roll, over
    several stickers. So a wide tag names no size: the page is the paper chosen
    for the printer, unturned, and the tag starts at its top left corner."""
    page_w, page_h, turn = _turned(s)
    paper = "auto" if page_w > page_h else f"{page_w:g}mm {page_h:g}mm"
    out = [f"<!doctype html><html><head><meta charset='utf-8'><title>{escape(title)}</title><style>",
           f"@page{{size:{paper};margin:0}}", _css(s),
           f".page{{width:{page_w:g}mm;height:{page_h:g}mm;overflow:hidden;break-after:page;break-inside:avoid}}"
           f".page .tag{{transform-origin:0 0;transform:{turn}}}"
           ".page:last-of-type{break-after:auto}"
           # a paper a hair shorter than the tag must not push out an empty sticker
           f"@media print{{.page{{height:min({page_h:g}mm,100vh)}}}}"
           "@media screen{body{background:#e9e6e0;padding:6mm}.page{background:#fff;margin:0 auto 3mm}}"
           "</style></head><body>"]
    # The roll preview is relative to the sticker. The driver uses the printhead origin.
    s = dict(s, offset_x=s["offset_x"] + s.get("tag_origin", 0.0))
    for tag, copies in items:
        out += [f"<div class='page'><div class='tag'>{_printed(tag, s)}</div></div>"] * max(0, int(copies))
    out.append(_FIT)
    if auto_print:
        out.append("<script>window.addEventListener('load',()=>setTimeout(()=>window.print(),300))</script>")
    return "".join(out) + "</body></html>"


def at(items: list[tuple], n: int):
    """(tag, which copy, copies) of the nth tag to come out, or None."""
    if n < 1:
        return None
    for tag, copies in items:
        if n <= copies:
            return tag, n, copies
        n -= copies
    return None


def _sticker(tag: dict, s: dict, cls: str = "") -> str:
    """The sticker on its backing paper, as it leaves the printer."""
    left = s["tag_side"] == "left"
    x, body = (s["tag_tail"] if left else 0.0), s["tag_w"] - s["tag_tail"]
    return (f"<div class='tag {cls}'>"
            f"<div class='paper tail' style='left:{0.5 if left else body - .5}mm;width:{max(s['tag_tail'], 0)}mm'></div>"
            f"<div class='paper' style='left:{x + .4:.2f}mm;width:{body - .8:.2f}mm'></div>"
            f"<div class='fold' style='left:{x + half(s):.2f}mm'></div>{_printed(tag, s)}</div>")


def preview_html(items: list[tuple], s: dict, page: int = 1) -> str:
    """Tag number `page` of the job: on the roll, then its front and back once folded."""
    hit = at(items, page)
    if hit is None:
        return "<!doctype html><html><body></body></html>"
    roll = [(at(items, page - 1), "other"), (hit, "now"), (at(items, page + 1), "other")]
    zoom = min(3.0, (VIEW_W - 14) / half(s))
    stub = 4.0          # mm of tail shown beside a folded tag
    faces = []
    for side, name, at_left in (("front", "Front", True), ("back", "Back", False)):
        tail = f"<div class='paper stub' style='{'left' if at_left else 'right'}:0'></div>"
        corners = "1.2mm 0 0 1.2mm" if at_left else "0 1.2mm 1.2mm 0"
        faces.append(
            f"<h4>{name}</h4><div class='face' style='zoom:{zoom:.3f};width:{half(s) + stub}mm;height:{s['tag_h']}mm;"
            f"{'margin-left' if at_left else 'margin-right'}:auto'>{tail}"
            f"<div class='paper sheet' style='{'left' if at_left else 'right'}:{stub}mm;width:{half(s)}mm;border-radius:{corners}'>"
            f"{_face(hit[0], side, s)}</div></div>")
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><style>{_css(s)}"
        f"body{{width:{VIEW_W}mm;background:transparent;padding:3mm 0 4mm;overflow:hidden}}"
        "h4{margin:4mm 4mm 1.6mm;font-size:10.5pt;font-weight:600;color:#6b6459}h4:first-child{margin-top:0}"
        f".roll{{background:#dcd6c6;padding:1.5mm 0;width:{s['tag_w']}mm;margin:0 auto;border-radius:1mm;overflow:hidden}}"
        f".roll .tag{{margin:{ROLL_GAP / 2}mm 0}}.roll .other{{opacity:.4}}"
        ".paper{position:absolute;top:0;height:100%;background:#fff;border-radius:1.2mm}"
        f".tail{{top:{(s['tag_h'] - TAIL_H) / 2}mm;height:{TAIL_H}mm;border-radius:.6mm}}"
        ".fold{position:absolute;top:0;height:100%;border-left:.25mm dashed #b9b1a1}"
        ".face{position:relative;margin:0 auto;filter:drop-shadow(0 .3mm .6mm rgba(0,0,0,.22))}"
        f".stub{{width:5mm;top:{(s['tag_h'] - TAIL_H) / 2}mm;height:{TAIL_H}mm;border-radius:0}}"
        ".sheet{overflow:hidden}"
        "</style></head><body><h4>Out of the printer</h4><div class='roll'>"
        + "".join(_sticker(h[0], s, cls) for h, cls in roll if h) + "</div>" + "".join(faces) + _FIT + "</body></html>")
