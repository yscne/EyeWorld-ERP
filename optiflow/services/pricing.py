"""Line money math shared by sales orders, POS sales, refunds and quotations.

Every discount comes off before GST, so a discount lowers the tax too:

    gross = qty * rate
    disc  = line discount (amount, or percent of gross) + its share of any
            bill-level discount
    pay   = gross - disc

The rate is the MRP, which already includes GST (incl_tax on the line): the
customer pays exactly that, and the GST is taken out of it.

    total = pay
    tax   = pay * tax_rate / (1 + tax_rate)      (tax_rate: 0.05 = 5%)
    net   = pay - tax                 (the taxable value)

Lines saved before this rule have incl_tax off and keep GST on top:

    net   = pay,  tax = net * tax_rate,  total = net + tax

The same formula runs in the browser (static/pricing.js); keep them in step.
"""


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def line_discount(qty: float, rate: float, disc_pct=None, disc_value=None) -> float:
    """The line's discount amount. A percent wins when given (> 0), else the
    amount. Never more than the line's gross value, never negative."""
    gross = max(qty * rate, 0.0)
    pct = _f(disc_pct)
    disc = gross * pct / 100.0 if pct > 0 else _f(disc_value)
    return round(min(max(disc, 0.0), gross), 2)


def spread_bill_discount(nets: list[float], amount: float) -> list[float]:
    """Split a bill-level discount over lines in proportion to their net value,
    rounded to paise; the last line takes the rounding remainder. A discount
    larger than the bill is capped at the bill."""
    amount = round(max(_f(amount), 0.0), 2)
    base = sum(max(n, 0.0) for n in nets)
    if amount <= 0 or base <= 0:
        return [0.0 for _ in nets]
    amount = min(amount, round(base, 2))
    shares, left = [], amount
    live = [i for i, n in enumerate(nets) if n > 0]
    for i, n in enumerate(nets):
        if n <= 0:
            shares.append(0.0)
            continue
        if i == live[-1]:
            share = round(min(left, n), 2)
        else:
            share = round(min(amount * n / base, n), 2)
        shares.append(share)
        left = round(left - share, 2)
    return shares


def amounts(qty: float, rate: float, discount: float, tax_rate: float, incl_tax: bool) -> dict:
    """gross / disc / pay / net / tax / total for one line whose discount amount
    is known. incl_tax: the rate includes GST (see above)."""
    gross = round(qty * rate, 2)
    disc = round(min(max(discount, 0.0), max(gross, 0.0)), 2)
    pay, r = round(gross - disc, 2), tax_rate or 0.0
    tax = round(pay * r / (1 + r) if incl_tax else pay * r, 2)
    net = round(pay - tax, 2) if incl_tax else pay
    return {"gross": gross, "disc": disc, "pay": pay, "net": net, "tax": tax,
            "total": round(net + tax, 2)}


def line_amounts(ln) -> dict:
    """amounts() of a saved sale, order or quotation line."""
    rate = ln.unit_price if hasattr(ln, "unit_price") else ln.price
    return amounts(ln.qty or 0.0, rate or 0.0, ln.discount or 0.0, ln.tax_rate or 0.0, bool(ln.incl_tax))


def discount_given(lines, taxable: float) -> float:
    """What came off a bill in all: the lines' discounts, plus the bill
    discount that older bills kept outside their lines."""
    rows = [line_amounts(ln) for ln in lines]
    outside = round(sum(a["net"] for a in rows) - (taxable or 0.0), 2)
    return round(sum(a["disc"] for a in rows) + max(outside, 0.0), 2)


def net_sql(line, discount: bool = True):
    """The taxable value of a saved line as an SQL expression, for reports."""
    from sqlalchemy import case
    pay = line.qty * line.unit_price
    if discount:
        pay = pay - line.discount
    return pay / case((line.incl_tax == True, 1.0 + line.tax_rate), else_=1.0)  # noqa: E712
