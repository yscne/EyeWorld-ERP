"""Who may give how much discount.

Salespeople up to 5%, the branch manager up to 10%, more than that only the
admin. Above a person's own limit a sales order is saved but held, and a till
sale cannot be checked out, until someone who may give that much approves it.

The discount is measured per line against the product's own price, so lowering
the rate counts as a discount too. Promotions the system gives and loyalty
points the customer redeems do not count.

Nobody types a rate over a product's own price while selling, the admin
included (fixed_rate): what comes off is a discount, so it is seen and limited.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ApprovalRequest, Product, Promotion, SalesOrder, SalesOrderLine, User
from .sync_capture import capture, txn

SALES_MAX, MANAGER_MAX = 5.0, 10.0
SLACK = 0.05          # paise rounding never trips a limit
TRIGGER = "discount_pct"


def fixed_rate(product: Product | None, typed, agreed=()) -> float:
    """The rate a product is sold at: its own price, or one agreed before on the same
    order or quotation. Another rate is refused. A product without a price, and an
    item made to order, have none of their own: those are sold at the rate typed."""
    rate = round(float(typed or 0), 2)
    own = round(float(product.price or 0), 2) if product is not None else 0.0
    if own <= 0 or (product.sku or "").startswith("SO-"):
        return rate
    if rate <= 0:
        return own
    if abs(rate - own) < 0.006 or any(abs(rate - round(float(a or 0), 2)) < 0.006 for a in agreed):
        return rate
    raise ValueError(f"the rate of {product.name} is fixed at {own:.2f}. Add it again at that rate, or give a discount instead")


def limit_for(user) -> float:
    role = getattr(user, "role", "")
    return 100.0 if role == "admin" else MANAGER_MAX if role == "manager" else SALES_MAX


def approver(pct: float) -> str:
    """Who must approve this much: 'manager' or 'admin'."""
    return "manager" if pct <= MANAGER_MAX + SLACK else "admin"


APPROVER_NAME = {"manager": "the branch manager", "admin": "an admin"}


def may_decide(user, req: ApprovalRequest) -> bool:
    """A discount is approved by someone whose own limit covers it, for their shop."""
    if user.role == "admin":
        return True
    if user.role != "manager" or (user.shop_id and req.shop_id and user.shop_id != req.shop_id):
        return False
    return req.trigger != TRIGGER or req.amount <= MANAGER_MAX + SLACK


def promo_off(session: Session, product: Product, shop_id: int | None) -> float:
    """What a running promotion takes off one unit."""
    if session.info.get("no_promos") is None:
        session.info["no_promos"] = session.execute(select(Promotion.id).where(
            Promotion.active == True).limit(1)).first() is None  # noqa: E712
    if session.info["no_promos"]:
        return 0.0
    from .phase7 import best_promotion_for
    best = best_promotion_for(session, product, shop_id)
    return float(best["off"]) if best else 0.0


def line_pct(session: Session, product: Product | None, shop_id: int | None,
             qty: float, unit_price: float, net: float) -> float:
    """How far a line's net value is below the product's price, in percent."""
    each = unit_price
    if product:
        each = max((product.price or 0.0) - promo_off(session, product, shop_id), 0.0) or unit_price
    full = each * qty
    return max(round((full - net) * 100 / full, 2), 0.0) if full > 0 else 0.0


def order_pct(session: Session, order: SalesOrder) -> float:
    """The highest discount on any line of a saved order."""
    session.flush()
    worst = 0.0
    for ln in session.execute(select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars():
        net = (ln.qty or 0) * (ln.unit_price or 0) - (ln.discount or 0)
        worst = max(worst, line_pct(session, session.get(Product, ln.product_id) if ln.product_id else None,
                                    order.shop_id, ln.qty or 0, ln.unit_price or 0, net))
    return worst


def deal(session: Session, order: SalesOrder) -> list[tuple]:
    """What the customer gets at which price: an approval covers exactly this."""
    session.flush()
    return sorted((ln.product_id or 0, ln.qty, ln.unit_price, ln.discount or 0.0) for ln in session.execute(
        select(SalesOrderLine).where(SalesOrderLine.order_id == order.id)).scalars())


def drop_requests(session: Session, order: SalesOrder, t) -> None:
    for req in session.execute(select(ApprovalRequest).where(
            ApprovalRequest.trigger == TRIGGER, ApprovalRequest.entity == "sales_order",
            ApprovalRequest.entity_id == order.id, ApprovalRequest.status == "pending")).scalars():
        req.status, req.decided_at = "cancelled", datetime.utcnow()
        capture(session, req, "update", t)


def judge_order(session: Session, order: SalesOrder, user, before: list | None = None,
                was: str = "") -> bool:
    """Hold an order whose discount is above this user's limit, with a request
    for approval. before/was: the deal and its state before an edit; an edit
    that leaves the prices alone keeps the earlier answer. True when held."""
    pct = order_pct(session, order)
    if before is not None and was in ("", "approved") and deal(session, order) == before:
        return False
    with txn() as t:
        if before is not None and was == "pending" and deal(session, order) == before and pct > limit_for(user) + SLACK:
            return True
        drop_requests(session, order, t)
        if pct <= limit_for(user) + SLACK:
            order.disc_state = ""
            return False
        order.disc_state = "pending"
        req = ApprovalRequest(trigger=TRIGGER, entity="sales_order", entity_id=order.id,
                              shop_id=order.shop_id, requested_by=user.id, amount=pct,
                              detail=f"{order.number}: up to {pct:g}% discount, order total {order.total:.2f}")
        session.add(req)
        session.flush()
        capture(session, req, "insert", t)
        capture(session, order, "update", t)
    return True


def hold_reason(order: SalesOrder) -> str:
    """Why an order may not go further yet, or ''."""
    if order.disc_state == "pending":
        return "its discount is waiting for approval"
    if order.disc_state == "rejected":
        return "its discount was not approved — lower it first"
    return ""


def decide_order(session: Session, req: ApprovalRequest, user_id: int, approved: bool) -> None:
    """The answer reaches the order: approved, it goes on to head office and the lab."""
    order = session.get(SalesOrder, req.entity_id)
    if not order or order.disc_state != "pending":
        return
    from . import notices
    with txn() as t:
        order.disc_state = "approved" if approved else "rejected"
        if approved:
            order.disc_ok_pct = req.amount
        capture(session, order, "update", t)
    if approved:
        go_ahead(session, order, order.created_by or user_id)
    notices.post(session, shop_id=order.shop_id, kind="discount", user_id=user_id,
                 title=f"Discount {'approved' if approved else 'not approved'}: {order.number}",
                 body=(f"Up to {req.amount:g}% is approved. The order can go on." if approved else
                       f"{req.amount:g}% was not approved. Edit the order and lower the discount."),
                 link=f"/orders/{order.id}")


def go_ahead(session: Session, order: SalesOrder, user_id: int | None) -> None:
    """What happens to a new order once nothing holds it: head office is asked
    for the stock the shop lacks, and the lab job is made."""
    from .orders import make_lab_job
    from .stock_requests import request_for_order
    request_for_order(session, order, user_id)
    if order.lab_wait:
        with txn() as t:
            make_lab_job(session, order, order.lab_wait, t)
            order.lab_wait = ""
            capture(session, order, "update", t)


# ------------------------------------------------------------------- the till
def cart_pct(session: Session, shop_id: int, items: list[dict], bill_discount: float) -> float:
    from . import pricing
    rows = []
    for it in items:
        p = session.get(Product, int(it.get("product_id") or 0))
        qty = float(it.get("qty", 1) or 0)
        price = float(it.get("unit_price", p.price if p else 0) or 0)
        # the till prices promotions with the first shop's offers
        rows.append((p, qty, price, max(qty * price - float(it.get("discount", 0) or 0), 0.0)))
    shares = pricing.spread_bill_discount([r[3] for r in rows], bill_discount)
    worst = 0.0
    for (p, qty, price, net), share in zip(rows, shares):
        a = line_pct(session, p, shop_id, qty, price, net - share)
        worst = max(worst, min(a, line_pct(session, p, 1, qty, price, net - share)))
    return worst


def cart_key(shop_id: int, items: list[dict], bill_discount: float) -> str:
    """Fingerprint of a cart: an approval is good for this cart only."""
    rows = sorted([int(i.get("product_id") or 0), round(float(i.get("qty", 1) or 0), 3),
                   round(float(i.get("unit_price", 0) or 0), 2), round(float(i.get("discount", 0) or 0), 2)]
                  for i in items)
    raw = json.dumps([int(shop_id), rows, round(float(bill_discount or 0), 2)])
    return hashlib.sha256(raw.encode()).hexdigest()


def ask_for_cart(session: Session, *, shop_id: int, items: list[dict], bill_discount: float,
                 user) -> ApprovalRequest:
    key = cart_key(shop_id, items, bill_discount)
    old = session.execute(select(ApprovalRequest).where(
        ApprovalRequest.ref == key, ApprovalRequest.requested_by == user.id,
        ApprovalRequest.status.in_(("pending", "approved")))).scalars().first()
    if old:
        return old
    pct = cart_pct(session, shop_id, items, bill_discount)
    if pct <= limit_for(user) + SLACK:
        raise ValueError("this discount needs no approval")
    names = []
    for it in items:
        p = session.get(Product, int(it.get("product_id") or 0))
        names.append(f"{float(it.get('qty', 1)):g} × {p.name if p else '?'}")
    with txn() as t:
        req = ApprovalRequest(trigger=TRIGGER, entity="pos_cart", entity_id=0, shop_id=shop_id,
                              requested_by=user.id, amount=pct, ref=key,
                              detail=f"Till sale: {', '.join(names)}"[:300])
        session.add(req)
        session.flush()
        capture(session, req, "insert", t)
    return req


def use_cart_approval(session: Session, *, shop_id: int, items: list[dict], bill_discount: float,
                      user) -> None:
    """Raises ValueError unless this cart may be sold at this discount."""
    pct = cart_pct(session, shop_id, items, bill_discount)
    if pct <= limit_for(user) + SLACK:
        return
    key = cart_key(shop_id, items, bill_discount)
    req = session.execute(select(ApprovalRequest).where(
        ApprovalRequest.ref == key, ApprovalRequest.requested_by == user.id,
        ApprovalRequest.status == "approved")).scalars().first()
    if not req:
        raise ValueError(f"a {pct:g}% discount is above your {limit_for(user):g}% limit — "
                         f"ask {APPROVER_NAME[approver(pct)]} to approve it")
    with txn() as t:
        req.status = "used"       # one approval, one sale
        capture(session, req, "update", t)


def waiting(session: Session, user, limit: int = 20) -> list[dict]:
    """Discount requests this person can answer now."""
    if user.role not in ("admin", "manager"):
        return []
    reqs = session.execute(select(ApprovalRequest).where(
        ApprovalRequest.status == "pending", ApprovalRequest.trigger == TRIGGER)
        .order_by(ApprovalRequest.id.desc()).limit(200)).scalars().all()
    users = {u.id: u.full_name or u.username for u in session.execute(select(User)).scalars()}
    return [{"req": r, "by": users.get(r.requested_by, "")} for r in reqs
            if may_decide(user, r) and (r.requested_by != user.id or user.role == "admin")][:limit]
