"""Shared business helpers: numbering, stock levels, cost layers."""
from __future__ import annotations

import re

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..models import StockMove

# how an eye reads on every bill, form and request: right, left, both
EYES = {"od": "RE", "os": "LE", "ou": "BE"}


def eye_label(raw) -> str:
    """RE, LE or BE for a stored eye (od/os/ou on orders, R/L/Both on purchases)."""
    key = str(raw or "").strip().lower()
    return EYES.get({"r": "od", "l": "os", "both": "ou"}.get(key, key), str(raw or "").strip())


def next_number(session: Session, table, prefix: str, field: str = "number",
                sep: str = "-", width: int = 6, tag: bool = True, start: int = 1) -> str:
    """The next number in a series: REQ-000042. A shop computer numbers in its
    own series (REQ-S2-000007) so two computers never hand out the same one."""
    from .node import is_shop, node_number
    if tag and is_shop():
        prefix = f"{prefix}{sep}S{node_number()}"
    col = getattr(table, field)
    series = f"{prefix}{sep}[0-9]*"
    if session.info.get("only_shop"):
        # a page of a one-shop account sees its own shop's rows (shop_scope),
        # but the numbers run across the shops: look at the full table
        last = session.execute(text(
            f'SELECT "{field}" FROM main."{table.__tablename__}" WHERE "{field}" GLOB :series '
            f'ORDER BY length("{field}") DESC, "{field}" DESC LIMIT 1'), {"series": series}).scalar()
    else:
        last = session.execute(
            select(col).where(col.op("GLOB")(series))
            .order_by(func.length(col).desc(), col.desc()).limit(1)
        ).scalar()
    n = start
    if last:
        m = re.search(r"(\d+)$", str(last))
        if m:
            n = int(m.group(1)) + 1
    return f"{prefix}{sep}{n:0{width}d}"


def stock_on_hand(session: Session, product_id: int, shop_id: int) -> float:
    q = (
        select(func.sum(StockMove.qty))
        .where(StockMove.product_id == product_id, StockMove.shop_id == shop_id)
    )
    return session.execute(q).scalar() or 0.0


def stock_map(session: Session, shop_id: int | None = None) -> dict[int, float]:
    q = select(StockMove.product_id, func.sum(StockMove.qty)).group_by(StockMove.product_id)
    if shop_id is not None:
        q = q.where(StockMove.shop_id == shop_id)
    return {pid: qty or 0.0 for pid, qty in session.execute(q).all()}


def on_shelf(session: Session, shop_id: int) -> dict[int, float]:
    """What is really in a shop: goods sent to another shop left the shelf when
    they were sent, though they leave the books (stock_map) only when the other
    shop receives them. Every screen that says what a shop has shows this."""
    from .stock_requests import in_transit_out
    qty = stock_map(session, shop_id)
    for pid, q in in_transit_out(session, shop_id).items():
        qty[pid] = round(qty.get(pid, 0.0) - q, 4)
    return qty


def free_stock(session: Session, shop_id: int | None, except_order: int | None = None) -> dict[int, float]:
    """What a shop can sell now: what is on its shelf less what is held for customers'
    orders (an order being edited keeps what it holds). The POS, the sales
    order form and Stock Levels all show this number. No shop: every shop's
    stock, nothing held taken off."""
    qty = on_shelf(session, shop_id) if shop_id else stock_map(session)
    if shop_id:
        from .reservations import held
        for pid, h in held(session, shop_id, except_order=except_order).items():
            qty[pid] = qty.get(pid, 0.0) - h
    return qty


def stock_by_shop(session: Session, shop_ids: list[int]) -> dict[int, dict[int, float]]:
    """{shop id: {product id: quantity on its shelf}}, leaving out products with none."""
    from .stock_requests import in_transit_out
    qty = {(sid, pid): q or 0.0 for sid, pid, q in session.execute(
        select(StockMove.shop_id, StockMove.product_id, func.sum(StockMove.qty))
        .where(StockMove.shop_id.in_(shop_ids))
        .group_by(StockMove.shop_id, StockMove.product_id))}
    out: dict[int, dict[int, float]] = {sid: {} for sid in shop_ids}
    for (sid, pid), q in in_transit_out(session).items():
        if sid in out:
            qty[sid, pid] = qty.get((sid, pid), 0.0) - q
    for (sid, pid), q in qty.items():
        if round(q, 2):
            out[sid][pid] = round(q, 2)
    return out


# ------------------------------------------------------------- narrations
_JUNK_WORDS = frozenset({
    "test", "tests", "testing", "tested", "asdf", "asdfg", "qwer", "qwert",
    "xyz", "abc", "abcd", "demo", "dummy", "sample", "na", "none", "nil",
    "tmp", "temp", "junk", "blah", "foo", "bar", "zzz", "aaa", "bbb",
    "xxx", "hello",
})


def validate_narration(raw: str, field_label: str = "Narration") -> str:
    """Return '' when the narration looks genuine, else a human message.

    Rule (business requirement): at least two words, every word carrying at
    least two letters, and none of the words a known placeholder such as
    "test". Keeps accident-free audit trails on stock/credit documents.
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return f"{field_label} is required — please describe the reason."
    words = text.split(" ")
    if len(words) < 2:
        return (f"{field_label} must be at least two words "
                '(e.g. "damaged during display rearrange").')
    for w in words:
        letters = "".join(ch for ch in w if ch.isalpha())
        if len(letters) < 2:
            return (f"{field_label}: every word needs at least two letters "
                    "— please describe the reason properly.")
        if "".join(ch for ch in letters.lower() if ch.isalpha()) in _JUNK_WORDS:
            return (f'{field_label}: "{w}" is not a genuine description — '
                    "please write what actually happened.")
    return ""
