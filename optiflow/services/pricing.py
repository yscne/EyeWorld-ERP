"""Line money math shared by sales orders, POS sales, refunds and quotations.

Every discount comes off before GST, so a discount lowers the tax too:

    gross = qty * rate
    disc  = line discount (amount, or percent of gross) + its share of any
            bill-level discount
    net   = gross - disc              (the taxable value)
    tax   = net * tax_rate            (tax_rate is a fraction: 0.05 = 5%)
    total = net + tax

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


def amounts(qty: float, rate: float, discount: float, tax_rate: float) -> dict:
    """gross / disc / net / tax / total for one line whose discount amount is known."""
    gross = round(qty * rate, 2)
    disc = round(min(max(discount, 0.0), max(gross, 0.0)), 2)
    net = round(gross - disc, 2)
    tax = round(net * (tax_rate or 0.0), 2)
    return {"gross": gross, "disc": disc, "net": net, "tax": tax,
            "total": round(net + tax, 2)}
