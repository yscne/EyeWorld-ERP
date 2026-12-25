"""Fold-over tags for a label printer: one sticker per item, a front and a back.

The sizes were measured on photos of the shops' roll. Its backing paper is 85 mm
wide and carries a sticker of about 11.8 mm high every 14.4 mm, each with 54 mm to
print on and a 27 mm tail. The 54 mm fold in the middle (glue inside) into a 27 mm
tag, and the tail goes round the frame's temple:

    tail on the right:   [ front | back ]------
    tail on the left:   ------[ front | back ]

Both halves read the same way up and the front is always the left one.

A tag is laid out in the printer's own dots (services/dots.py) and drawn once, as a
picture of the whole paper width and one sticker high. The preview shows that picture,
and the Windows app puts the same dots on a page of exactly that size
(windows/app/LabelPrinter.cs). Browsers receive one fixed-size PDF page per sticker.
"""
from __future__ import annotations

import base64
import zlib
from html import escape
from io import BytesIO

from reportlab.lib.units import mm
from reportlab.pdfbase.pdfdoc import PDFDictionary, PDFName
from reportlab.pdfgen.canvas import Canvas

from .dots import bars, blank, cap_height, cut, descent, fit, per_mm, png, width, write
from .labels import encode, values_of

PAD_X, PAD_Y = 1.6, 1.1         # kept clear at the edges of each half, mm: how far a roll may sit off and nothing is lost
GAP, BAR_GAP = 0.36, 0.5        # between two lines, and above and below the bars, mm
QUIET = 10                      # blank modules Code 128 wants on each side
THIN = 0.19                     # bars narrower than this are hard to scan, mm
BARS, BARS_MIN = 3.0, 2.4       # height of the bars, mm: wanted, and what still scans
MIN_PT = 5.0
PITCH = 14.4                    # from one sticker on the roll to the next, mm
TAIL_H = 2.0
VIEW_W = 92.0                   # the preview is drawn this wide, mm

FIELDS = [("shop_name", "Shop name"), ("branch_name", "Branch name"), ("brand", "Brand"),
          ("product_name", "Product name"), ("product_type", "Product type"), ("subcategory", "Subcategory"), ("vendor", "Supplier code"), ("model", "Model"),
          ("colour", "Colour"), ("size", "Frame size"), ("product_code", "Product code"),
          ("hsn", "HSN code"), ("price", "Amount / retail price")]
KEYS = [k for k, _ in FIELDS]
ROWS = [("shop_name",), ("branch_name",), ("brand",), ("product_type", "product_code", "subcategory", "vendor"),
        ("model",), ("colour", "size"), ("product_name",), ("hsn",)]       # what shares a line, top to bottom
HEADS = ("shop_name", "branch_name", "brand")                              # in the larger type
BACK_ROWS = 5
JOIN = " · "


def _lines(fields, values: dict) -> list[tuple[str, list[str]]]:
    """(first field, what stands on the line) from top to bottom."""
    rows = [(row[0], [values[k] for k in row if k in fields and values[k]]) for row in ROWS]
    return [(k, parts) for k, parts in rows if parts]


def _fit(parts: list[str], cap: int, room: int, low: int, face: str) -> tuple[str, int]:
    """One line of text, smaller if it has to be. If that is not enough its longest part is
    cut, so a supplier's code beside a long product type still prints whole."""
    parts, joined = list(parts), JOIN.join(parts)
    while cap > low and width(joined, cap, face) > room:
        cap -= 1
    while len(parts) > 1 and width(JOIN.join(parts), cap, face) > room:
        n = max(range(len(parts)), key=lambda i: width(parts[i], cap, face))
        if len(parts[n]) < 5:
            break
        parts[n] = parts[n].rstrip("…")[:-1].rstrip() + "…"
    return cut(JOIN.join(parts), cap, room, face), cap


def _values(product, s: dict, company: str, branch: str, vendor: str) -> dict[str, str]:
    """The label fields, the supplier's code, and a category under another one as type +
    subcategory. In capitals: letters that hang below the line would touch the bars."""
    from sqlalchemy.orm import object_session
    v = values_of(product, s, company=company, branch=branch) | {"vendor": vendor, "subcategory": ""}
    cat = getattr(product, "category", None)
    db = object_session(cat) if cat and cat.parent_id else None
    parent = db.get(type(cat), cat.parent_id) if db else None
    if parent:
        v.update(product_type=parent.name, subcategory=cat.name)
    return {k: t if k == "price" else " ".join(t.upper().split()) for k, t in v.items()}


def vendor_codes(db, product_ids) -> dict[int, str]:
    """The supplier each product last came from."""
    from sqlalchemy import select
    from ..models import GRN, GRNLine, Supplier
    q = (select(GRNLine.product_id, Supplier.code).join(GRN, GRN.id == GRNLine.grn_id)
         .join(Supplier, Supplier.id == GRN.supplier_id).where(GRNLine.product_id.in_(list(product_ids) or [0]))
         .order_by(GRN.received_date, GRN.id))
    return {pid: code or "" for pid, code in db.execute(q)}


def half(s: dict) -> float:
    return s["tag_body"] / 2


def body_left(s: dict) -> float:
    """Where the printable part starts on the paper, mm from its left edge."""
    return s["tag_left"] if s["tag_side"] == "right" else s["tag_w"] - s["tag_left"] - s["tag_body"]


def _two_lines(text: str, cap: int, room: int, face: str) -> list[str]:
    """Break a long name between words, onto two lines at most."""
    if width(text, cap, face) <= room:
        return [text]
    words, first = text.split(), ""
    while words and width((first + " " + words[0]).strip(), cap, face) <= room:
        first = (first + " " + words.pop(0)).strip()
    return [first, " ".join(words)] if first and words else [text]


def _place(rows: list[tuple[str, int]], y: int, gap: int, w: int, face: str) -> list[dict]:
    """Lines one under the other from y on, each in the middle."""
    out = []
    for text, cap in rows:
        y += cap
        out.append({"text": text, "cap": cap, "x": max(0, (w - width(text, cap, face)) // 2), "line": y})
        y += gap
    return out


def build(product, s: dict, *, company: str, branch: str, value: str, vendor: str = "") -> dict:
    """The front and back of one item's tag, every position in dots from the top left of its half."""
    v = _values(product, s, company, branch, vendor)
    value, font = value.strip(), s["font"]
    d = per_mm(s["tag_dpi"])
    w, pad = round(half(s) * d), round(PAD_X * d)
    room, top = w - 2 * pad, round(PAD_Y * d)
    tall = round(s["tag_h"] * d) - 2 * top
    gap, bar_gap, low = max(1, round(GAP * d)), max(1, round(BAR_GAP * d)), cap_height(MIN_PT, d)
    notes = []

    # ---- front: lines, bars, then the number on the left and the price on the right
    lines = _lines([k for k in s["tag_front"] if not (k == "product_code" and v[k] == value.upper())], v)
    price = v["price"] if "price" in s["tag_front"] else ""
    number = value if s["show_number"] else ""
    modules, used = encode(value, "code128")
    # bars a whole number of printer dots wide stay even, so they scan
    dot = int(min(s["bar_width"] * d, w / (len(modules) + 2 * QUIET)) + 1e-6)
    if dot / d < THIN:              # a scanner misses hair-thin bars sooner than a little of the blank beside them
        dot = max(1, int(min(s["bar_width"] * d, room / len(modules)) + 1e-6))
    if dot * len(modules) > room:
        notes.append("the code is too long for this tag: use a shorter code or a wider tag")
    elif dot / d < THIN:
        notes.append("bars this thin may not scan: use a shorter code or a wider tag")

    def front(size):
        """The lines, the foot, and the height left for the bars."""
        rows = [_fit(parts, cap_height(size if k in HEADS else max(MIN_PT, size - 1.5), d), room, low, font) for k, parts in lines]
        foot = []
        if price:           # never cut: the number gives way
            foot.append(fit(price, cap_height(size + 0.5, d), int(room * (0.62 if number else 1)), 5, font))
        if number:
            left = room - (width(*foot[0], font) + round(d) if price else 0)
            foot.insert(0, fit(number, cap_height(size, d), left, low, font))
        used_up = sum(c for _, c in rows) + gap * max(0, len(rows) - 1) + (bar_gap if rows else 0)
        if foot:
            used_up += bar_gap + max(c for _, c in foot) + max(descent(*part, font) for part in foot)
        return rows, foot, tall - used_up

    size = s["tag_text"]
    while size > MIN_PT and front(size)[2] < BARS * d:
        size = round(size - 0.25, 2)
    while front(size)[2] < BARS_MIN * d and lines:
        lines.pop()
        if "some lines on the front are left out so that the barcode still scans" not in notes:
            notes.append("some lines on the front are left out so that the barcode still scans")
    rows, foot, bar_h = front(size)
    if bar_h < BARS_MIN * d:
        notes.append("the sticker is too low: the barcode is too short to scan")
    spare = max(0, bar_h - round(s["bar_height"] * d))
    bar_h = max(1, bar_h - spare)
    y = top + spare // 2
    placed = _place(rows, y, gap, w, font)
    y = placed[-1]["line"] + bar_gap if placed else y
    face = {"lines": placed, "number": number, "price": price,
            "bars": {"x": max(0, (w - dot * len(modules)) // 2), "y": y, "h": bar_h, "dot": dot, "modules": modules}}
    if foot:
        line = y + bar_h + bar_gap + max(c for _, c in foot)
        for n, (text, cap) in enumerate(foot):
            wide = width(text, cap, font)
            x = (w - wide) // 2 if len(foot) == 1 else pad if n == 0 else w - pad - wide
            placed.append({"text": text, "cap": cap, "x": x, "line": line})

    # ---- back: what the item is
    texts = _lines(s["tag_back"], v)
    more = BACK_ROWS - len(texts) - bool(s["extra_line"])
    names = []
    for k, parts in texts:
        if k == "product_name" and more > 0:
            names += [(k, [x]) for x in _two_lines(parts[0], cap_height(max(MIN_PT, s["tag_text"] - 1), d), room, font)]
        else:
            names.append((k, parts))
    if s["extra_line"]:
        names.append(("extra", [s["extra_line"].upper()]))

    def back(size):
        rows = [_fit(parts, cap_height(size if k in HEADS else max(MIN_PT, size - 1), d), room, low, font) for k, parts in names]
        return rows, sum(c for _, c in rows) + gap * max(0, len(rows) - 1) + (descent(*rows[-1], font) if rows else 0)
    size = s["tag_text"]
    while size > MIN_PT and back(size)[1] > tall:
        size = round(size - 0.25, 2)
    if back(size)[1] > tall:
        notes.append("too many lines on the back: some are left out")
        while back(size)[1] > tall:
            names.pop()
    rows, high = back(size)
    spread = gap + min(round(0.5 * d), (tall - high) // max(1, len(rows) - 1)) if len(rows) > 1 else gap
    high += (spread - gap) * max(0, len(rows) - 1)
    reverse = {"lines": _place(rows, top + (tall - high) // 2, spread, w, font)}
    if any("…" in ln["text"] for ln in face["lines"] + reverse["lines"]):
        notes.append("a long line is cut to fit")
    return {"value": value, "symbology": used, "front": face, "back": reverse, "notes": notes}


# ------------------------------------------------------------------ drawing
def _face(tag: dict, side: str, s: dict):
    """One printed half. Drawn by itself, so nothing can run over the fold."""
    d = per_mm(s["tag_dpi"])
    im = blank(round(half(s) * d), round(s["tag_h"] * d))
    for ln in tag[side]["lines"]:
        write(im, ln["x"], ln["line"], ln["text"], ln["cap"], s["font"])
    b = tag[side].get("bars")
    if b:
        bars(im, b["x"], b["y"], b["modules"], b["dot"], b["h"])
    return im


def _paper(front, back, s: dict):
    """Both halves in their place on the paper: its full width, one sticker high."""
    d = per_mm(s["tag_dpi"])
    im = blank(round(s["tag_w"] * d), round(s["tag_h"] * d))
    x = round(body_left(s) * d)
    im.paste(front, (x, 0))
    im.paste(back, (x + front.width, 0))
    # Browser-only calibration. Never crop ink or wrap dots onto the opposite edge.
    dx, dy = (round(v * d) for v in s.get("browser_shift", (0, 0)))
    if (dx or dy) and (bounds := im.getbbox()):
        left, top, right, bottom = bounds
        moved = blank(*im.size)
        moved.paste(im, (max(-left, min(dx, im.width - right)), max(-top, min(dy, im.height - bottom))))
        return moved
    return im


def picture(tag: dict, s: dict):
    return _paper(_face(tag, "front", s), _face(tag, "back", s), s)


def trial_picture(s: dict):
    """A sticker to see where the print lands: a frame 1 mm inside the edges and a line on the fold."""
    d = per_mm(s["tag_dpi"])
    w, h, in_, thick = round(half(s) * d), round(s["tag_h"] * d), round(d), max(2, round(d / 4))
    faces = []
    for name, more, left in (("FRONT", "TEST STICKER", True), ("BACK", "FRAME IS 1 MM INSIDE", False)):
        im = blank(w, h)
        x0, x1 = (in_, w) if left else (0, w - in_)
        im.paste(1, (x0, in_, x1, in_ + thick))
        im.paste(1, (x0, h - in_ - thick, x1, h - in_))
        im.paste(1, (in_, in_, in_ + thick, h - in_) if left else (w - in_ - thick, in_, w - in_, h - in_))
        for y in range(in_ + 2 * thick, h - in_ - 2 * thick, 2 * thick):        # the fold
            im.paste(1, (w - 1, y, w, y + thick) if left else (0, y, 1, y + thick))
        # Exercise both the scanner and uniform ink coverage at the actual print size.
        code = "12345678"
        modules = encode(code, "code128")[0]
        dot = max(1, (w - 2 * (in_ + thick)) // (len(modules) + 2 * QUIET))
        y = in_ + thick + round(.45 * d)
        high = min(round(3.5 * d), (h - 2 * y) // 2)
        if left and dot * len(modules) <= w - 2 * (in_ + thick):
            bars(im, (w - dot * len(modules)) // 2, y, modules, dot, high)
            label = "TEST " + code
        else:
            im.paste(1, (2 * in_, y, w - 2 * in_, y + high))
            label = "SOLID BLACK"
        text, cap = fit(label, min(cap_height(7, d), h - 2 * y - high - thick), w - 4 * in_, 5, s["font"])
        write(im, (w - width(text, cap, s["font"])) // 2, h - y, text, cap, s["font"])
        faces.append(im)
    return _paper(*faces, s)


def _dots(im) -> str:
    """The picture for the Windows app: rows of dots from the top, 8 to a byte and 1 for ink, deflated."""
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    return base64.b64encode(packer.compress(im.tobytes()) + packer.flush()).decode()


def job(pictures: list[tuple], s: dict, title: str) -> dict:
    """What the Windows app needs to print. pictures: [(picture, copies)]"""
    d = per_mm(s["tag_dpi"])
    return {"title": title, "paper": s["tag_w"], "height": s["tag_h"], "dpi": s["tag_dpi"],
            "wide": round(s["tag_w"] * d), "high": round(s["tag_h"] * d),
            "tags": [{"dots": _dots(im), "copies": int(n)} for im, n in pictures if int(n) > 0]}


def _img(im, d: float, cls: str = "") -> str:
    return (f"<img class='ink {cls}' alt='' style='width:{im.width / d:.4f}mm;height:{im.height / d:.4f}mm' "
            f"src='data:image/png;base64,{base64.b64encode(png(im, 4 if cls else 1)).decode()}'>")


def pages_pdf(pictures, s: dict, title: str) -> bytes:
    """One physical page per copy, independent of Chrome's print viewport."""
    output = BytesIO()
    w, h = s["tag_w"] * mm, s["tag_h"] * mm
    pdf = Canvas(output, pagesize=(w, h), pageCompression=1, pdfVersion=(1, 6))
    pdf.setTitle(title)
    pdf.setViewerPreference("PrintScaling", "None")
    pdf._doc.Catalog.OpenAction = PDFDictionary({"S": PDFName("Named"), "N": PDFName("Print")})
    for index, (im, copies) in enumerate(pictures):
        # Keep the thermal printer's one-bit dots, including text, at their native pitch.
        # A form lets all copies reuse one image. PDF uses 0 for ink.
        name = f"Sticker{index}"
        pdf.beginForm(name, 0, 0, w, h)
        pdf.drawInlineImage(im.point(lambda v: 0 if v else 255), 0, 0, width=w, height=h)
        pdf.endForm()
        for _ in range(copies):
            pdf.doForm(name)
            pdf.showPage()
    pdf.save()
    return output.getvalue()


def at(items: list[tuple], n: int):
    """(tag, which copy, copies) of the nth tag to come out, or None."""
    if n < 1:
        return None
    for tag, copies in items:
        if n <= copies:
            return tag, n, copies
        n -= copies
    return None


def _sticker(tag: dict, s: dict, cls: str) -> str:
    """The sticker on its backing paper, as it leaves the printer."""
    x, body, left = body_left(s), s["tag_body"], s["tag_side"] == "left"
    tail = x - s["tag_tail"] if left else x + body
    return (f"<div class='tag {cls}'><div class='paper tail' style='left:{tail - (0 if left else 1):.2f}mm;width:{s['tag_tail'] + 1:.2f}mm'></div>"
            f"<div class='paper' style='left:{x:.2f}mm;width:{body:.2f}mm'></div>"
            f"<div class='fold' style='left:{x + body / 2:.2f}mm'></div>{_img(picture(tag, s), per_mm(s['tag_dpi']), 'fine')}</div>")


def preview_html(items: list[tuple], s: dict, page: int = 1) -> str:
    """Tag number `page` of the job: on the roll, then its front and back once folded."""
    hit = at(items, page)
    if hit is None:
        return "<!doctype html><html><body></body></html>"
    roll = [(at(items, page - 1), "other"), (hit, "now"), (at(items, page + 1), "other")]
    d, zoom = per_mm(s["tag_dpi"]), min(3.0, (VIEW_W - 14) / half(s))
    stub = 4.0          # mm of tail shown beside a folded tag
    faces = []
    for side, name, at_left in (("front", "Front", True), ("back", "Back", False)):
        edge = "left" if at_left else "right"
        corners = "1.5mm 0 0 1.5mm" if at_left else "0 1.5mm 1.5mm 0"
        faces.append(
            f"<h4>{name}</h4><div class='face' style='zoom:{zoom:.3f};width:{half(s) + stub}mm;height:{s['tag_h']}mm;margin-{edge}:auto'>"
            f"<div class='paper stub' style='{edge}:0'></div>"
            f"<div class='paper sheet' style='{edge}:{stub}mm;width:{half(s)}mm;border-radius:{corners}'>"
            f"{_img(_face(hit[0], side, s), d, 'fine')}</div></div>")
    words = " / ".join(ln["text"] for side in ("front", "back") for ln in hit[0][side]["lines"])
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>*{box-sizing:border-box}html,body{margin:0;padding:0}"
        f"body{{width:{VIEW_W}mm;background:transparent;padding:3mm 0 4mm;overflow:hidden;font-family:Arial,sans-serif}}"
        "h4{margin:4mm 4mm 1.6mm;font-size:10.5pt;font-weight:600;color:#6b6459}h4:first-child{margin-top:0}"
        f".roll{{background:#dcd6c6;padding:1.2mm 0;width:{s['tag_w']}mm;margin:0 auto;border-radius:1mm;overflow:hidden}}"
        f".tag{{position:relative;width:{s['tag_w']}mm;height:{s['tag_h']}mm;margin:{max(PITCH - 11.8, 1) / 2:.2f}mm 0}}.other{{opacity:.4}}"
        ".ink{position:absolute;left:0;top:0;display:block}.paper{position:absolute;top:0;height:100%;background:#fff;border-radius:1.5mm}"
        f".tail,.stub{{top:{(s['tag_h'] - TAIL_H) / 2:.2f}mm;height:{TAIL_H}mm;border-radius:1mm}}"
        ".fold{position:absolute;top:0;height:100%;border-left:.25mm dashed #b9b1a1}"
        ".face{position:relative;margin:0 auto;filter:drop-shadow(0 .3mm .6mm rgba(0,0,0,.22))}.stub{width:5mm;border-radius:0}.sheet{overflow:hidden}"
        f"</style></head><body aria-label='{escape(words, quote=True)}'><h4>Out of the printer</h4><div class='roll'>"
        + "".join(_sticker(h[0], s, cls) for h, cls in roll if h) + "</div>" + "".join(faces) + "</body></html>")
