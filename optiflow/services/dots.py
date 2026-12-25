"""Text and bars drawn in a label printer's own dots.

A label printer can only put down a dot or leave it, 8 to the millimetre at
203 dpi, so a capital letter on a frame tag is 10 to 15 dots high. Drawn by a
browser or a printer driver, letters that small come out thin and uneven, and a
bar can gain or lose a dot. Here each letter is fitted to whole dots once, so it
looks the same wherever it stands, and a bar is a whole number of dots wide.

Pictures are Pillow images in mode "1" where 1 is a dot of ink.
"""
from __future__ import annotations

import io
import math
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .labels import FONTS, PT_MM

FINE = 8                # a letter is drawn this many times finer, then fitted to the dots
INK = 128               # a dot is printed when at least half of it is covered
SPACING = 0.15          # dots added between two letters
ELLIPSIS = "…"

# Arial Bold comes with every Windows and Mac. Squeezed to 0.82 it is as narrow as
# Arial Narrow Bold, which only comes with Office. The last one is part of reportlab.
_FONTS = (("arialbd.ttf", 0.82), ("Arial Bold.ttf", 0.82), ("LiberationSans-Bold.ttf", 0.82), ("VeraBd.ttf", 0.68))
# The other fonts to choose from (labels.FONTS), under their names on Windows and on a Mac, each
# squeezed so that a line holds about as much as in Arial. Letters one lacks come from Arial.
_CHOICES = {
    "tahoma": (("tahomabd.ttf", 0.8), ("Tahoma Bold.ttf", 0.8)),
    "verdana": (("verdanab.ttf", 0.72), ("Verdana Bold.ttf", 0.72)),
    "trebuchet": (("trebucbd.ttf", 0.9), ("Trebuchet MS Bold.ttf", 0.9)),
    "impact": (("impact.ttf", 1.0), ("Impact.ttf", 1.0)),
    "times": (("timesbd.ttf", 0.88), ("Times New Roman Bold.ttf", 0.88)),
    "courier": (("courbd.ttf", 0.8), ("Courier New Bold.ttf", 0.8)),
}
_INKS = {"times": 84, "courier": 100, "impact": 168}     # thin strokes must not break off, thick ones not close up
_SPARE = ("arialuni.ttf", "Arial Unicode.ttf", "segoeuib.ttf", "NirmalaB.ttf", "Nirmala.ttc")     # for letters Arial does not have


def per_mm(dpi: int) -> float:
    return 8.0 if dpi == 203 else dpi / 25.4        # "203 dpi" printers have 8 dots to the millimetre


def cap_height(pt: float, d: float) -> int:
    """Dots a capital letter of this type size is high."""
    return max(5, round(pt * PT_MM * 0.716 * d))


def _folders() -> list[Path]:
    import reportlab
    return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts", Path("/System/Library/Fonts/Supplemental"),
            Path("/Library/Fonts"), Path("/usr/share/fonts/truetype/liberation"), Path(reportlab.__file__).parent / "fonts"]


def fonts() -> list[tuple[str, str]]:
    """(key, name) of the fonts this computer can draw tags in."""
    return [(k, name) for k, (name, _) in FONTS.items()
            if k == "arial" or any((folder / n).exists() for n, _ in _CHOICES[k] for folder in _folders())]


@lru_cache(maxsize=None)
def _faces(face: str = "arial") -> list[tuple[str, float, float]]:
    """(file, squeeze, height of a capital letter at size 1) of the fonts this computer has: the one chosen, then the others."""
    found = []
    for names in (_CHOICES.get(face, ()), _FONTS, [(n, 0.82) for n in _SPARE]):
        for name, squeeze in names:
            for folder in _folders():
                path = str(folder / name)
                if os.path.exists(path):
                    try:
                        found.append((path, squeeze, -ImageFont.truetype(path, 1000).getbbox("H", anchor="ls")[1] / 1000))
                    except OSError:
                        continue
                    break
    return found


@lru_cache(maxsize=256)
def _font(path: str, size: float):
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


def _has(font, char: str) -> bool:
    """Whether the font can draw it: otherwise it draws the same box as for a character that does not exist."""
    return char.isspace() or bytes(font.getmask(char)) != bytes(font.getmask("\U0010fffe"))


@lru_cache(maxsize=8192)
def _letter(char: str, cap: int, face: str = "arial"):
    """(dots, how far left of the pen they start, how far above the line, how far the pen moves on)."""
    if char == "₹":
        return _rupee(cap)
    faces = _faces(face)
    for path, squeeze, height in faces:
        font = _font(path, cap / height * FINE)
        if _has(font, char):
            break
    else:
        if char != "?":
            return _letter("?", cap, face)
        path, squeeze, height = faces[0]
        font = _font(path, cap / height * FINE)
    step = font.getlength(char) * squeeze / FINE
    if char.isspace():
        return None, 0, 0, step
    side, below = 2, max(3, cap // 3)
    above = cap + max(3, cap // 3)
    wide, high = math.ceil(step) + 2 * side + 2, above + below
    ink = _INKS.get(face, INK) if any(path.endswith(n) for n, _ in _CHOICES.get(face, ())) else INK
    best = None
    for shift in range(FINE):       # where on the dots the letter comes out sharpest
        fine = Image.new("L", (round(wide * FINE / squeeze), high * FINE), 0)
        ImageDraw.Draw(fine).text(((side + shift / FINE) * FINE / squeeze, above * FINE), char, font=font, fill=255, anchor="ls")
        grey = fine.resize((wide, high), Image.Resampling.BOX)
        doubt = sum(min(v, 255 - v) * n for v, n in enumerate(grey.histogram()))
        if best is None or doubt < best[0]:
            best = doubt, grey
    return best[1].point(lambda v: 255 if v >= ink else 0).convert("1"), side, above, step


def _rupee(cap: int):
    """The rupee sign. Many fonts lack it, and at this size its lines run together in the others:
    here at least two blank dots stay between them."""
    if cap >= 14:
        thick = thin = max(2, round(cap * 0.135))
        second, bowl = round(cap * 0.27), round(cap * 0.54)
    else:
        thick, thin, second, bowl = (2, 1, 4, 7) if cap >= 12 else (1, 1, 3, 6) if cap >= 9 else (1, 1, 2, 4)
    wide, down = round(cap * 0.64), max(2.0, cap * 0.155)       # down: how thick the round side and the leg are
    middle, right, low = wide * 0.42, wide * 0.9, bowl + thin
    f = FINE
    im = Image.new("L", (wide * f, cap * f), 0)
    d = ImageDraw.Draw(im)
    d.ellipse([(2 * middle - right) * f, 0, right * f - 1, low * f - 1], fill=255)
    d.ellipse([(2 * middle - right + down) * f, thick * f, (right - down) * f - 1, bowl * f - 1], fill=0)
    d.rectangle([0, 0, middle * f, cap * f], fill=0)            # of that ring only the right half is wanted
    d.rectangle([0, 0, wide * f, thick * f - 1], fill=255)
    d.rectangle([0, second * f, wide * f, (second + thin) * f - 1], fill=255)
    d.rectangle([0, bowl * f, middle * f, low * f - 1], fill=255)
    lean = down * 1.45
    d.polygon([(wide * 0.12 * f, bowl * f), ((wide * 0.12 + lean) * f, bowl * f), (wide * 0.95 * f, cap * f),
               ((wide * 0.95 - lean) * f, cap * f)], fill=255)
    grey = im.resize((wide, cap), Image.Resampling.BOX)
    return grey.point(lambda v: 255 if v >= INK else 0).convert("1"), 0, cap, wide + max(1, round(cap * 0.09))


def width(text: str, cap: int, face: str = "arial") -> int:
    """Dots the text takes."""
    return round(sum(_letter(c, cap, face)[3] + SPACING for c in text) - (SPACING if text else 0))


def descent(text: str, cap: int, face: str = "arial") -> int:
    """Printed dots below the baseline, e.g. the comma in a price."""
    below = 0
    for char in text:
        dots, _, above, _ = _letter(char, cap, face)
        if dots is not None and (bounds := dots.getbbox()):
            below = max(below, bounds[3] - above)
    return below


def write(im: Image.Image, x: float, line: int, text: str, cap: int, face: str = "arial") -> None:
    """Text from x on, standing on the given row of dots."""
    for char in text:
        dots, left, above, step = _letter(char, cap, face)
        if dots is not None:
            im.paste(1, (round(x) - left, line - above), dots)
        x += step + SPACING


def cut(text: str, cap: int, room: int, face: str = "arial") -> str:
    """As much of the text as fits."""
    if width(text, cap, face) <= room:
        return text
    while text and width(text + ELLIPSIS, cap, face) > room:
        text = text[:-1]
    return text.rstrip() + ELLIPSIS


def fit(text: str, cap: int, room: int, smallest: int, face: str = "arial") -> tuple[str, int]:
    """The text, smaller if it has to be, cut only when that is not enough."""
    while cap > smallest and width(text, cap, face) > room:
        cap -= 1
    return cut(text, cap, room, face), cap


def bars(im: Image.Image, x: int, y: int, modules: str, dot: int, high: int) -> None:
    """A barcode, each module `dot` dots wide."""
    d = ImageDraw.Draw(im)
    for n, on in enumerate(modules):
        if on == "1":
            d.rectangle([x + n * dot, y, x + (n + 1) * dot - 1, y + high - 1], fill=1)


def blank(wide: int, high: int) -> Image.Image:
    return Image.new("1", (wide, high), 0)


def png(im: Image.Image, larger: int = 1) -> bytes:
    """Black dots on nothing, for the screen."""
    if larger > 1:
        im = im.resize((im.width * larger, im.height * larger), Image.Resampling.NEAREST)
    flat = im.convert("L").point(lambda v: 1 if v else 0).convert("P")
    flat.putpalette([255, 255, 255, 0, 0, 0])
    out = io.BytesIO()
    flat.save(out, "PNG", bits=1, transparency=0, optimize=True)
    return out.getvalue()
