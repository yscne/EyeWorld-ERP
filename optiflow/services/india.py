"""India localization pack: INR formatting, GST engine, fiscal year, payroll.

Place-of-supply logic: if the selling branch's state == customer's state
(intra-state) the tax splits CGST + SGST; otherwise IGST. Rates come from
TaxRates/Products; this module only splits and formats.
"""
from __future__ import annotations

from datetime import date, datetime

CURRENCY = "INR"
SYMBOL = "\u20b9"

# states for place-of-supply dropdown (short list of common ones + UTs)
STATES = [
    "Andhra Pradesh", "Assam", "Bihar", "Chhattisgarh", "Delhi", "Goa",
    "Gujarat", "Haryana", "Himachal Pradesh", "Jammu & Kashmir", "Jharkhand",
    "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Odisha",
    "Puducherry", "Punjab", "Rajasthan", "Tamil Nadu", "Telangana",
    "Uttar Pradesh", "Uttarakhand", "West Bengal",
]


def state_for_place(place: str, current: str) -> str:
    """GST state for a customer's free-text place: a state name typed as the
    place (e.g. "Tamil Nadu") is honoured, a town keeps the current state."""
    wanted = (place or "").strip().lower()
    return next((s for s in STATES if s.lower() == wanted), current)


def group(v: float, places: int = 2) -> str:
    """Indian digit grouping: 12,34,567.89"""
    neg = v < 0
    v = abs(round(float(v), places))
    s = f"{v:.{places}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts) + "," + tail
    return f"-{whole}.{frac}" if neg else f"{whole}.{frac}"


def money(v: float, with_symbol: bool = True) -> str:
    s = group(v)
    return f"{SYMBOL}{s}" if with_symbol else s


def words_inr(v: float) -> str:
    """Amount in words for invoices (rupees + paise)."""
    ones = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight",
            "Nine", "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen",
            "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy",
            "Eighty", "Ninety"]

    def three(n: int) -> str:
        out = []
        if n >= 100:
            out.append(ones[n // 100] + " Hundred")
            n %= 100
        if n >= 20:
            out.append(tens[n // 10] + ("-" + ones[n % 10] if n % 10 else ""))
        elif n:
            out.append(ones[n])
        return " ".join(out)

    v = round(float(v), 2)
    rupees = int(v)
    paise = int(round((v - rupees) * 100))
    if rupees == 0 and paise == 0:
        return "Zero Rupees Only"
    parts = []
    crore = rupees // 10_000_000
    lakh = (rupees % 10_000_000) // 100_000
    thousand = (rupees % 100_000) // 1000
    rest = rupees % 1000
    if crore:
        parts.append(three(crore) + " Crore")
    if lakh:
        parts.append(three(lakh) + " Lakh")
    if thousand:
        parts.append(three(thousand) + " Thousand")
    if rest:
        parts.append(three(rest))
    out = " ".join(parts) + " Rupees"
    if paise:
        out += " and " + three(paise) + " Paise"
    return out + " Only"


# ------------------------------------------------------------------ GST
def split_gst(tax_amount: float, seller_state: str, buyer_state: str) -> dict:
    """Split a tax amount into CGST/SGST (intra-state) or IGST (inter-state)."""
    tax_amount = round(float(tax_amount or 0.0), 2)
    intra = (seller_state or "").strip().lower() == (buyer_state or "").strip().lower()
    if intra:
        half = round(tax_amount * 100) // 2 / 100      # an odd paisa goes to SGST, as on the order screen
        return {"intra": True, "cgst": half, "sgst": round(tax_amount - half, 2), "igst": 0.0}
    return {"intra": False, "cgst": 0.0, "sgst": 0.0, "igst": tax_amount}


def hsn_summary(lines, intra: bool, hsn_of=None) -> list[dict]:
    """Taxable value and GST per HSN/SAC code and rate, as a tax invoice lists
    them. lines: sale lines (the discount already includes the bill's)."""
    from . import pricing
    rows: dict[tuple, dict] = {}
    for ln in lines:
        code = (getattr(ln, "hsn_code", "") or (hsn_of(ln) if hsn_of else "")) or "—"
        rate = ln.tax_rate or 0.0
        amt = pricing.line_amounts(ln)
        row = rows.setdefault((code, rate), {"hsn": code, "rate": rate, "taxable": 0.0, "tax": 0.0})
        row["taxable"] = round(row["taxable"] + amt["net"], 2)
        row["tax"] = round(row["tax"] + amt["tax"], 2)
    for row in rows.values():
        row.update(split_gst(row["tax"], "x", "x" if intra else "y"))
    return sorted(rows.values(), key=lambda r: (r["hsn"], r["rate"]))


def gst_line_rate(tax_rate: float) -> float:
    """GST rates are the same statutory slabs; tax_rate is a fraction (0.05, 0.12, 0.18, 0.28)."""
    return float(tax_rate or 0.0)


# ------------------------------------------------------------------ fiscal year
def fy_start(year: int | None = None) -> date:
    """Indian FY starts April 1. Passing year=2026 returns FY 2026-27 (2026-04-01)."""
    if year is not None:
        return date(year, 4, 1)
    d = date.today()
    y = d.year if d.month >= 4 else d.year - 1
    return date(y, 4, 1)


def fy_end(year: int | None = None) -> date:
    d = fy_start(year)
    return date(d.year + 1, 3, 31)


def fy_label(year: int | None = None) -> str:
    d = fy_start(year)
    return f"FY {d.year}-{str(d.year + 1)[2:]}"


# ------------------------------------------------------------------ payroll (India)
def pf_wages(basic: float, da: float = 0.0, ceiling: float = 15000.0) -> float:
    """EPF wage base is capped at the statutory ceiling by default."""
    return min(basic + da, ceiling)
