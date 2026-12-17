"""What head office sells to the shops.

Head office buys the stock and sells it on to every shop, branch or franchise,
at cost plus that shop's rate: goods bought for 1,00,000 reach a shop with a
10 % rate at 1,10,000.

- The price is fixed on the parcel when it is sent (TransferLine.unit_price);
  changing a shop's rate later changes only what is sent after that.
- The sale is booked when the shop takes the parcel in. What arrives damaged
  or missing, and what head office takes back, is credited at the same price.
- Stock keeps its real cost everywhere, so the company's stock value and profit
  do not move when goods change shelves. The price sits in four accounts that
  cancel out across the company: what head office is due and its margin, what
  the shop owes and the rate it paid.
- A shop's own goods coming back to it (a frame head office fitted lenses into)
  and goods one shop sends another are not sold.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (GRN, CostCenter, MaterialReturn, ParcelProblem, Product, Shop, StockMove, StockRequest,
                      StockRequestLine, Transfer, TransferLine)
from . import accounting

DUE_FROM_SHOPS = "1240"
DUE_TO_HO = "2160"
HO_MARGIN = "4290"
SHOP_RATE = "5060"
STOCK = "1300"
SHRINKAGE = "5170"
INTERNAL = (HO_MARGIN, SHOP_RATE)      # the company selling to itself: left out of its own P&L
MAX_RATE = 500.0
KINDS = {"branch": "Branch", "franchise": "Franchise"}


# --------------------------------------------------------------------- the shop
def kind_of(shop: Shop) -> str:
    return "franchise" if shop.is_franchise else "branch"


def read_terms(form) -> tuple[bool, float]:
    """(is a franchise, rate in %) from a shop form."""
    kind = str(form.get("kind") or "").strip()
    if kind not in KINDS:
        raise ValueError("choose whether the shop is a branch or a franchise")
    raw = str(form.get("supply_rate") or "").strip().rstrip("%").strip()
    if not raw:
        raise ValueError("enter the shop's rate in %, or 0 to sell at cost")
    try:
        rate = float(raw)
    except ValueError:
        raise ValueError("enter the shop's rate as a number, e.g. 10")
    if not 0 <= rate <= MAX_RATE:       # also refuses "nan"
        raise ValueError(f"the rate is between 0 and {MAX_RATE:g} %")
    return kind == "franchise", round(rate, 2)


def rate_of(shop: Shop | None) -> float:
    return float(shop.supply_rate or 0.0) if shop else 0.0


def price(cost: float, rate: float) -> float:
    """Kept to 4 places, so a large quantity of a cheap item still adds up."""
    return round(float(cost or 0.0) * (1 + rate / 100), 4)


# ------------------------------------------------------------------- the parcel
def bought_costs(session: Session, reqs: list[StockRequest]) -> dict[int, float]:
    """What head office paid, per product, for goods it bought for these requests."""
    out: dict[int, float] = {}
    for req in reqs:
        if not req.po_id:
            continue
        rows = session.execute(
            select(StockMove.product_id, func.sum(StockMove.qty * StockMove.unit_cost), func.sum(StockMove.qty))
            .where(StockMove.ref_type == "grn", StockMove.reason == "grn",
                   StockMove.ref_id.in_(select(GRN.id).where(GRN.po_id == req.po_id)),
                   StockMove.product_id.in_(select(StockRequestLine.product_id)
                                            .where(StockRequestLine.request_id == req.id)))
            .group_by(StockMove.product_id)).all()
        for pid, value, qty in rows:
            if qty and qty > 0:
                out[pid] = round(float(value) / float(qty), 4)
    return out


def _shops_own(session: Session, order_id: int | None, shop_id: int, ho_id: int) -> dict[int, float]:
    """Goods the shop itself sent head office for this order, not yet returned."""
    if not order_id:
        return {}

    def moved(src: int, dst: int, *where) -> dict[int, float]:
        return {pid: float(q or 0) for pid, q in session.execute(
            select(TransferLine.product_id, func.sum(TransferLine.qty))
            .join(Transfer, Transfer.id == TransferLine.transfer_id)
            .where(Transfer.order_id == order_id, Transfer.from_shop == src, Transfer.to_shop == dst, *where)
            .group_by(TransferLine.product_id)).all()}

    sent = moved(shop_id, ho_id, Transfer.status == "received")
    back = moved(ho_id, shop_id, Transfer.status != "cancelled", TransferLine.unit_price.is_(None)) if sent else {}
    return {pid: q - back.get(pid, 0.0) for pid, q in sent.items() if q - back.get(pid, 0.0) > 1e-9}


def add_lines(session: Session, tr: Transfer, goods: list[tuple[int, float]],
              reqs: list[StockRequest] | None = None) -> None:
    """The lines of a parcel, priced when head office sends it to a shop."""
    src, dst = session.get(Shop, tr.from_shop), session.get(Shop, tr.to_shop)
    sold = bool(src and dst and src.is_head_office and not dst.is_head_office)
    costs = bought_costs(session, reqs or []) if sold else {}
    own = _shops_own(session, tr.order_id, dst.id, src.id) if sold else {}
    if sold:
        tr.rate_pct = rate_of(dst)
    for pid, q in goods:
        p = session.get(Product, pid)
        cost = float(p.cost or 0.0) if p else 0.0
        theirs = min(own.get(pid, 0.0), q) if sold else q
        if theirs > 1e-9:
            own[pid] = own.get(pid, 0.0) - theirs
            session.add(TransferLine(transfer_id=tr.id, product_id=pid, qty=theirs, unit_cost=cost))
        if q - theirs > 1e-9:
            cost = costs.get(pid, cost)
            session.add(TransferLine(transfer_id=tr.id, product_id=pid, qty=q - theirs, unit_cost=cost,
                                     unit_price=price(cost, tr.rate_pct)))


def sold_lines(session: Session, transfer_id: int) -> list[TransferLine]:
    return list(session.execute(select(TransferLine).where(
        TransferLine.transfer_id == transfer_id, TransferLine.unit_price.is_not(None))
        .order_by(TransferLine.id)).scalars())


# -------------------------------------------------------------------- the books
def _cc(session: Session, shop_id: int) -> int | None:
    shop = session.get(Shop, shop_id)
    return session.execute(select(CostCenter.id).where(CostCenter.code == f"CC-{shop.code}")).scalar() if shop else None


def _book(session: Session, tr: Transfer, memo: str, value: float, cost: float, user_id: int | None,
          *, against: str = STOCK, undo: bool = False) -> None:
    """Both sides of a sale to a shop (undo: of its credit). `against` is where
    the cost sits: stock, or the loss when the goods are gone."""
    value, cost = round(value, 2), round(cost, 2)
    margin = round(value - cost, 2)
    if value < 0.005 and cost < 0.005:
        return
    for shop_id, rows in (
            (tr.from_shop, [(DUE_FROM_SHOPS, value, 0), (against, 0, cost), (HO_MARGIN, 0, margin)]),
            (tr.to_shop, [(against, cost, 0), (SHOP_RATE, margin, 0), (DUE_TO_HO, 0, value)])):
        rows = [(a, c, d) if undo else (a, d, c) for a, d, c in rows if d or c]
        accounting.post(session, memo, rows, source="shop_supply", ref_type="transfer", ref_id=tr.id,
                        ref_uuid=tr.uuid, shop_id=shop_id, user_id=user_id or 0,
                        cost_center_id=_cc(session, shop_id))


def on_received(session: Session, tr: Transfer, user_id: int | None = None) -> None:
    """The shop took the parcel in: it has bought what is in it."""
    lines = sold_lines(session, tr.id)
    if lines:
        _book(session, tr, f"Stock sold to the shop on {tr.number}",
              sum(x.qty * x.unit_price for x in lines), sum(x.qty * x.unit_cost for x in lines), user_id)


def credit(session: Session, transfer_id: int | None, product_id: int, qty: float, *, why: str,
           user_id: int | None = None, gone: bool = False) -> float:
    """Give the shop back what it was charged for these goods. gone: they are a
    loss (head office's, from now on) instead of going back into its stock.
    Returns the amount credited; 0 for goods that were never sold."""
    tr = session.get(Transfer, transfer_id) if transfer_id else None
    if tr is None or tr.status != "received":
        return 0.0
    left, value, cost = float(qty), 0.0, 0.0
    for x in sold_lines(session, tr.id):
        if x.product_id != product_id:
            continue
        q = min(left, x.qty - float(x.credited_qty or 0.0))
        if q > 1e-9:
            x.credited_qty = round(float(x.credited_qty or 0.0) + q, 3)
            left, value, cost = left - q, value + q * x.unit_price, cost + q * x.unit_cost
    _book(session, tr, f"Credit on {tr.number}: {why}"[:200], value, cost, user_id,
          against=SHRINKAGE if gone else STOCK, undo=True)
    return round(value, 2)


def credit_return(session: Session, ret: MaterialReturn, *, gone: bool, user_id: int | None = None) -> int | None:
    """Head office took goods back from a shop: credit what the shop paid.
    Returns the head office shop, or None when they were not sold to the shop."""
    stmt = (select(Transfer).join(TransferLine, TransferLine.transfer_id == Transfer.id)
            .where(Transfer.to_shop == ret.shop_id, Transfer.status == "received",
                   TransferLine.product_id == ret.product_id, TransferLine.unit_price.is_not(None),
                   TransferLine.qty - func.coalesce(TransferLine.credited_qty, 0.0) > 1e-9)
            .order_by(Transfer.id.desc()))
    if ret.transfer_id:
        stmt = stmt.where(Transfer.id == ret.transfer_id)
    elif ret.po_id:
        return None                    # its own purchase, delivered straight to the shop
    left, seller = float(ret.qty), None
    for tr in session.execute(stmt).scalars().unique().all():
        free = sum(x.qty - float(x.credited_qty or 0.0) for x in sold_lines(session, tr.id)
                   if x.product_id == ret.product_id)
        q = min(left, free)
        if q <= 1e-9:
            break
        credit(session, tr.id, ret.product_id, q, why=f"{ret.number} taken back", user_id=user_id, gone=gone)
        left, seller = left - q, tr.from_shop
    return seller


def problem_of(session: Session, damage_id: int) -> ParcelProblem | None:
    return session.execute(select(ParcelProblem).where(ParcelProblem.damage_id == damage_id)).scalars().first()


def charge_again(session: Session, damage_id: int, user_id: int | None = None) -> None:
    """Goods credited as lost turned up in the shop's stock after all."""
    pp = problem_of(session, damage_id)
    tr = session.get(Transfer, pp.transfer_id) if pp and pp.transfer_id else None
    if tr is None:
        return
    left, value, cost = float(pp.qty or 0.0), 0.0, 0.0
    for x in sold_lines(session, tr.id):
        if x.product_id != pp.product_id:
            continue
        q = min(left, float(x.credited_qty or 0.0))
        if q > 1e-9:
            x.credited_qty = round(x.credited_qty - q, 3)
            left, value, cost = left - q, value + q * x.unit_price, cost + q * x.unit_cost
    _book(session, tr, f"Found again from {tr.number}", value, cost, user_id, against=SHRINKAGE)


def loss_is_at(session: Session, pp: ParcelProblem) -> int:
    """The shop whose loss a parcel problem is: head office's once it credited the shop."""
    return pp.from_shop if pp.from_shop and pp.transfer_id and any(
        x.product_id == pp.product_id and (x.credited_qty or 0) > 0
        for x in sold_lines(session, pp.transfer_id)) else pp.shop_id


# ------------------------------------------------------------------- the totals
def totals_of(session: Session, transfer_id: int) -> dict | None:
    """What a parcel costs the shop, or None when it is not a sale."""
    lines = sold_lines(session, transfer_id)
    if not lines:
        return None
    net = [(x.qty - float(x.credited_qty or 0.0), x) for x in lines]
    value, cost = sum(q * x.unit_price for q, x in net), sum(q * x.unit_cost for q, x in net)
    return {"value": round(value, 2), "cost": round(cost, 2), "margin": round(value - cost, 2),
            "credited": round(sum(float(x.credited_qty or 0.0) * x.unit_price for x in lines), 2)}


def by_shop(session: Session, since=None) -> dict[int, dict]:
    """Per shop: what it bought from head office (arrived, less credits), what
    that cost, and the margin."""
    net = TransferLine.qty - func.coalesce(TransferLine.credited_qty, 0.0)
    stmt = (select(Transfer.to_shop, func.sum(net * TransferLine.unit_price), func.sum(net * TransferLine.unit_cost))
            .join(TransferLine, TransferLine.transfer_id == Transfer.id)
            .where(Transfer.status == "received", TransferLine.unit_price.is_not(None))
            .group_by(Transfer.to_shop))
    if since is not None:
        stmt = stmt.where(Transfer.received_at >= since)
    return {sid: {"value": round(float(v or 0), 2), "cost": round(float(c or 0), 2),
                  "margin": round(float(v or 0) - float(c or 0), 2)} for sid, v, c in session.execute(stmt).all()}
