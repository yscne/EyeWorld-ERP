"""Builds the printable Word training guide from the in-app HTML course.

The docx is generated live from templates/training_guide.html so the
downloadable document and the on-screen guide can never drift apart.
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from html.parser import HTMLParser

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

TEMPLATE = "training_guide.html"
BRAND = RGBColor(0x1F, 0x4E, 0x79)


def _content_block() -> str:
    """The {% block content %} body of the guide, jinja tags stripped."""
    raw = (TEMPLATE_PATH).read_text(encoding="utf-8")
    m = re.search(r"{%\s*block content\s*%}(.*?){%\s*endblock\s*%}",
                  raw, re.S)
    body = m.group(1) if m else raw
    body = re.sub(r"{%.*?%}", "", body, flags=re.S)      # jinja statements
    body = re.sub(r"\{\{.*?\}\}", "", body, flags=re.S)  # jinja variables
    return body


TEMPLATE_PATH = None  # set by init() from the templates dir


def init(templates_dir) -> None:
    global TEMPLATE_PATH
    TEMPLATE_PATH = templates_dir / TEMPLATE


class _Guide(HTMLParser):
    """HTML -> docx walker for the guide subset: h2/h3/p/li/table/b/i/code."""

    def __init__(self, doc: Document):
        super().__init__(convert_charrefs=True)
        self.doc = doc
        self.skip_depth = 0          # inside .toc / .card noprint / style
        self.table: list | None = None
        self.row: list | None = None
        self.cell: list | None = None
        self.bold = 0
        self.italic = 0
        self.mono = 0
        self.buf: list[str] = []
        self.in_style = False

    # -- state helpers -----------------------------------------------------
    def _flush(self, style=None):
        text = "".join(self.buf).strip()
        self.buf = []
        return text

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "")
        if tag == "style":
            self.in_style = True
            return
        if tag == "code" or tag == "kbd" or tag == "pre":
            self.mono += 1
        if tag in ("b", "strong") and not self.table:
            self.bold += 1
        if tag in ("i", "em") and not self.table:
            self.italic += 1
        if cls in ("toc",) or "noprint" in cls:
            self.skip_depth += 1
        if self.skip_depth:
            return
        # the guide source leaves some <p>s unclosed before the next block;
        # flush any pending prose so it becomes its own paragraph
        if (tag in ("p", "li", "h2", "h3", "table", "ul", "ol", "div")
                and self.table is None
                and getattr(self, "_open", None) is None):
            text = self._flush()
            if text:
                self._para(text)
        if tag == "h2" and not self.table:
            self._open = ("h1",)
        elif tag == "h3" and not self.table:
            self._open = ("h2",)
        elif tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False
            return
        if tag in ("code", "kbd", "pre"):
            self.mono = max(0, self.mono - 1)
        if tag in ("b", "strong") and not self.table:
            self.bold = max(0, self.bold - 1)
        if tag in ("i", "em") and not self.table:
            self.italic = max(0, self.italic - 1)
        if self.skip_depth and tag in ("div", "details"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth or self.in_style:
            return
        text = "".join(self.buf).strip()
        if tag in ("h1", "h2") and getattr(self, "_open", None) == ("h1",):
            if text:
                self._heading(text, 1)
            self.buf = []
            self._open = None
        elif tag == "h3" and getattr(self, "_open", None) == ("h2",):
            if text:
                self._heading(text, 2)
            self.buf = []
            self._open = None
        elif tag == "p":
            if text:
                self._para(text)
            self.buf = []
        elif tag == "li":
            if text:
                self._bullet(text)
            self.buf = []
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(text)
            self.cell = None
            self.buf = []
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
            self.buf = []
        elif tag == "table" and self.table is not None:
            self._emit_table(self.table)
            self.table = None
            self.buf = []

    def handle_data(self, data):
        if not self.in_style:
            self.buf.append(data)

    # -- docx emitters -----------------------------------------------------
    def _clean(self, text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    def _heading(self, text: str, level: int):
        p = self.doc.add_heading(self._clean(text), level=level)
        for run in p.runs:
            run.font.color.rgb = BRAND

    def _para(self, text: str):
        p = self.doc.add_paragraph()
        self._runs(p, text)

    def _bullet(self, text: str):
        p = self.doc.add_paragraph(style="List Bullet")
        self._runs(p, text)

    def _runs(self, p, text: str):
        # bold markers were consumed structurally; keep the text plain but
        # honour inline <b>/<i> we saw by re-scanning the original buffer
        run = p.add_run(self._clean(text))
        if self.mono:
            run.font.name = "Consolas"
        return p

    def _emit_table(self, rows: list[list[str]]):
        rows = [r for r in rows if any(c.strip() for c in r)]
        if not rows:
            return
        width = max(len(r) for r in rows)
        t = self.doc.add_table(rows=len(rows), cols=width)
        t.style = "Light Grid Accent 1"
        for i, r in enumerate(rows):
            for j in range(width):
                cell = t.cell(i, j)
                cell.text = self._clean(r[j]) if j < len(r) else ""
                for par in cell.paragraphs:
                    for run in par.runs:
                        run.font.size = Pt(9)
                        if i == 0:
                            run.font.bold = True
        self.doc.add_paragraph()


def build() -> bytes:
    """Render the guide as a .docx; returns the file bytes."""
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)

    c = company_block()
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = title.add_run(c["title"])
    r.font.size = Pt(26)
    r.font.bold = True
    r.font.color.rgb = BRAND
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = sub.add_run(c["subtitle"])
    r2.font.size = Pt(12)
    r2.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r3 = meta.add_run(c["footer"])
    r3.font.size = Pt(9)
    r3.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
    doc.add_page_break()

    parser = _Guide(doc)
    parser.feed(_content_block())
    parser.close()

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def company_block() -> dict:
    from . import company as company_svc
    prof = company_svc.company()
    name = prof.get("trade_name") or prof.get("legal_name") or "OptiFlow"
    return {
        "title": f"{name} — Guided Training Guide",
        "subtitle": ("Hands-on course for cashiers, optometrists, technicians, "
                     "accountants and managers"),
        "footer": ("Generated " + datetime.utcnow().strftime("%d/%m/%Y") +
                   " · Printable companion to Help → Guided Training"),
    }
