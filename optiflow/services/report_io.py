"""Financial-report import/export helpers.

Exports: CSV + XLSX with a Tally-style header block (company, report title,
period, generated-at timestamp, executed-by user) so printed/saved files carry
the same provenance as the on-screen print view.

Imports: delimiter-tolerant table parser (comma / semicolon / tab) used by the
journal-entry and chart-of-accounts CSV imports.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MIME = "text/csv; charset=utf-8"


def stamp(when: datetime | None = None) -> str:
    return (when or datetime.utcnow()).strftime("%d/%m/%Y %H:%M:%S")


def filestamp(when: datetime | None = None) -> str:
    return (when or datetime.utcnow()).strftime("%Y%m%d_%H%M%S")


def meta_rows(title: str, period: str, generated_at: str, executed_by: str,
              company: str) -> list[list]:
    return [
        [company],
        [title],
        [f"Period: {period}"],
        [f"Generated: {generated_at} (UTC)"],
        [f"Executed by: {executed_by}"],
    ]


def csv_bytes(title: str, period: str, executed_by: str, company: str,
              sheets: dict[str, tuple[list[str], list[list]]],
              when: datetime | None = None) -> io.BytesIO:
    """Single-sheet CSV export; when several sheets are supplied the first is
    exported and the rest appended below with a blank separator."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    generated_at = stamp(when)
    first = True
    for name, (headers, rows) in sheets.items():
        if not first:
            writer.writerow([])
        for mr in meta_rows(f"{title}" + (f" — {name}" if len(sheets) > 1 else ""),
                            period, generated_at, executed_by, company):
            writer.writerow(mr)
        writer.writerow([])
        writer.writerow(headers)
        for r in rows:
            writer.writerow(r)
        first = False
    return io.BytesIO(buf.getvalue().encode("utf-8-sig"))


def workbook_bytes(title: str, period: str, executed_by: str, company: str,
                   sheets: dict[str, tuple[list[str], list[list]]],
                   when: datetime | None = None) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    head_font = Font(bold=True, color="FFFFFF", size=11)
    head_fill = PatternFill("solid", fgColor="0F766E")
    meta_font = Font(bold=True, size=10)
    for name, (headers, rows) in sheets.items():
        ws = wb.create_sheet(title=name[:31] or "Report")
        for mr in meta_rows(title, period, stamp(when), executed_by, company):
            ws.append(mr)
        for row in ws.iter_rows(min_row=1, max_row=5, max_col=1):
            for cell in row:
                cell.font = meta_font
        ws["A1"].font = Font(bold=True, size=14, color="0F766E")
        ws.append([])
        ws.append(headers)
        for cell in ws[ws.max_row]:
            cell.font = head_font
            cell.fill = head_fill
            cell.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append(r)
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None),
                        default=10)
            ws.column_dimensions[col[0].column_letter].width = min(width + 2, 48)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


_DELIMS = (",", ";", "\t")


def parse_table(text: str) -> tuple[list[str], list[dict]]:
    """Parse pasted/uploaded CSV/TSV into (headers, row-dicts). Delimiter is
    the one producing the most consistent column count; a UTF-8 BOM from
    Excel saves is stripped."""
    text = text.lstrip("\ufeff").strip()
    if not text:
        return [], []
    best: tuple[tuple[int, int, int], str, list] | None = None
    for d in _DELIMS:
        parsed = list(csv.reader(io.StringIO(text), delimiter=d))
        widths = {len(r) for r in parsed if r}
        max_w = max(widths) if widths else 0
        rank = (0 if max_w > 1 else 1, len(widths), -max_w)
        if best is None or rank < best[0]:
            best = (rank, d, parsed)
    _, _, parsed = best
    parsed = [r for r in parsed if any(c.strip() for c in r)]
    if not parsed:
        return [], []
    headers = [h.strip().lower().replace(" ", "_") for h in parsed[0]]
    rows = []
    for raw in parsed[1:]:
        rec = {}
        for i, h in enumerate(headers):
            rec[h] = raw[i].strip() if i < len(raw) else ""
        rows.append(rec)
    return headers, rows


def upload_text(upload, fallback: str = "") -> str:
    """Read an UploadFile as text (utf-8 with BOM tolerance); fall back to a
    pasted textarea value."""
    if upload is not None:
        raw = upload.file.read() if hasattr(upload, "file") else upload.read()
        for enc in ("utf-8-sig", "utf-8", "cp1252"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    return fallback
