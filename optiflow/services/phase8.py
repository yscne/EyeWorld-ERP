"""Phase 8 business logic: funnel, recommendations, duplicates, royalties,
supplier scorecard, GST invoice builder, reorder intelligence."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import india


# ----------------------------------------------------------------- funnel
def conversion_funnel(session: Session, since: datetime | None = None,
                      shop_id: int | None = None) -> dict:
    """Walk-ins -> registrations -> exams -> quotations -> sales -> deliveries."""
    from ..models import (Customer, EyeExam, Quotation, Sale)
    since = since or (datetime.utcnow() - timedelta(days=90))

    def _q(model, col):
        q = select(func.count(col)).where(model.created_at >= since)
        if shop_id and hasattr(model, "shop_id"):
            q = q.where(model.shop_id == shop_id)
        return session.execute(q).scalar() or 0

    registrations = _q(Customer, Customer.id)
    exams = _q(EyeExam, EyeExam.id)
    quotes = _q(Quotation, Quotation.id)
    sales = session.execute(
        select(func.count(Sale.id)).where(Sale.created_at >= since,
                                          Sale.status == "completed")).scalar() or 0
    if shop_id:
        sales = session.execute(
            select(func.count(Sale.id)).where(Sale.created_at >= since,
                                              Sale.status == "completed",
                                              Sale.shop_id == shop_id)).scalar() or 0
    stages = [
        ("Walk-ins (est.)", max(registrations, sales, exams, 1)),
        ("Registrations", registrations),
        ("Eye Exams", exams),
        ("Quotations", quotes),
        ("Orders (sales)", sales),
    ]
    pct = []
    base = stages[0][1] or 1
    for label, n in stages:
        pct.append({"label": label, "value": n, "conv": round(100.0 * n / base, 1)})
    return {"stages": pct, "since": since.strftime("%d/%m/%Y")}


def staff_conversion(session: Session, since: datetime | None = None) -> list[dict]:
    """Per-seller conversion: quotations vs won sales."""
    from ..models import Quotation, Sale, Staff
    since = since or (datetime.utcnow() - timedelta(days=90))
    out = []
    for st in session.execute(select(Staff).where(Staff.active == True)).scalars().all():  # noqa: E712
        quotes = session.execute(select(func.count(Quotation.id)).where(
            Quotation.seller_id == st.id, Quotation.created_at >= since)).scalar() or 0
        won = session.execute(select(func.count(Quotation.id)).where(
            Quotation.seller_id == st.id, Quotation.status == "won")).scalar() or 0
        sales = session.execute(select(func.count(Sale.id)).where(
            Sale.seller_id == st.id, Sale.created_at >= since,
            Sale.status == "completed")).scalar() or 0
        if quotes or sales:
            out.append({"staff": st, "quotes": quotes, "won": won,
                        "sales": sales,
                        "win_pct": round(100.0 * won / quotes, 1) if quotes else 0.0})
    return sorted(out, key=lambda r: -r["sales"])


# ----------------------------------------------------------------- recommendations
def recommend_products(session: Session, customer_id: int | None,
                       prescription_id: int | None, budget: float | None,
                       limit: int = 6) -> list[dict]:
    """Rule + similarity engine: score catalog items for this customer.

    Signals: prescription powers (progressive/blue-cut), age (progressive 40+),
    budget vs price, past brand affinity, photochromic for outdoor workers.
    """
    from ..models import Customer, EyeExam, Product, Sale, SaleLine
    products = session.execute(select(Product).where(Product.active == True)).scalars().all()  # noqa: E712
    reasons: dict[int, list[str]] = {}
    scores: dict[int, float] = {}

    exam = presc_powers = None
    cust = session.get(Customer, customer_id) if customer_id else None
    if prescription_id:
        from ..models import Prescription
        p = session.get(Prescription, prescription_id)
        if p:
            presc_powers = (abs(p.right_sphere or 0), abs(p.left_sphere or 0),
                            abs(p.right_cylinder or 0))
    age = None
    if cust and cust.birth_date:
        age = (datetime.utcnow() - cust.birth_date).days // 365

    past_brands: set[int] = set()
    if cust:
        past = session.execute(
            select(SaleLine.product_id).join(Sale, SaleLine.sale_id == Sale.id)
            .where(Sale.customer_id == cust.id).limit(50)).scalars().all()
        for pid in past:
            p = session.get(Product, pid)
            if p and p.brand_id:
                past_brands.add(p.brand_id)

    for p in products:
        if p.kind not in ("frame", "lens", "contact_lens"):
            continue
        s = 0.0
        why: list[str] = []
        name_l = f"{p.name or ''} {p.description or ''}".lower()
        if p.kind == "lens":
            if age and age >= 40 and "progressive" in name_l:
                s += 4.0; why.append("age 40+ progressive benefit")
            if presc_powers and max(presc_powers) >= 4.0 and "high index" in name_l:
                s += 3.0; why.append("high prescription → high-index lens")
            if "blue" in name_l:
                s += 2.0; why.append("screen-use blue filter")
            if "photochromic" in name_l or "transition" in name_l:
                s += 1.5; why.append("outdoor light adaptation")
        if p.brand_id and p.brand_id in past_brands:
            s += 3.0; why.append("previous brand affinity")
        if budget and p.price:
            if p.price <= budget:
                s += 2.5; why.append("within budget")
            elif p.price <= budget * 1.2:
                s += 1.0; why.append("slightly above budget")
            else:
                s -= 2.0
        if cust and cust.loyalty_tier == "platinum" and p.price >= 5000:
            s += 1.0; why.append("platinum tier premium pick")
        s += 0.5  # baseline
        if s > 0.8:
            scores[p.id] = s
            reasons[p.id] = why or ["popular pick"]

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
    out = []
    for pid, s in ranked:
        p = session.get(Product, pid)
        out.append({"product": p, "score": round(s, 1), "reasons": reasons.get(pid, [])})
    return out


# ----------------------------------------------------------------- duplicates
def find_duplicate_customers(session: Session) -> list[dict]:
    """Same normalized phone or (similar name & same first 6 chars of phone)."""
    from ..models import Customer
    custs = session.execute(select(Customer).where(Customer.active == True)).scalars().all()  # noqa: E712
    by_phone: dict[str, list] = {}
    for c in custs:
        digits = "".join(ch for ch in c.phone if ch.isdigit())[-10:]
        if len(digits) >= 10:
            by_phone.setdefault(digits, []).append(c)
    out = []
    for digits, group in by_phone.items():
        if len(group) > 1:
            out.append({"key": f"phone …{digits}", "group": group})
    # similar name + same phone prefix
    by_prefix: dict[str, list] = {}
    for c in custs:
        digits = "".join(ch for ch in c.phone if ch.isdigit())
        by_prefix.setdefault(digits[:6], []).append(c) if len(digits) >= 6 else None
    import difflib
    seen: set[frozenset[int]] = set()
    for _k, g in by_phone.items():
        if len(g) > 1:
            for i in range(len(g)):
                for j in range(i + 1, len(g)):
                    seen.add(frozenset((g[i].id, g[j].id)))
    for prefix, group in by_prefix.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                pair = frozenset((a.id, b.id))
                if difflib.SequenceMatcher(None, (a.name or "").lower(), (b.name or "").lower()).ratio() > 0.87 \
                        and a.id != b.id and pair not in seen:
                    seen.add(pair)
                    out.append({"key": f"name≈ + phone {prefix}…", "group": [a, b]})
    return out


# ----------------------------------------------------------------- franchise royalty
def franchise_royalty(session: Session, year: int, month: int) -> list[dict]:
    """Monthly royalty per franchised branch: pct * net sales + fixed."""
    from ..models import FranchiseAgreement, Sale, Shop
    rows = []
    start = datetime(year, month, 1)
    end = datetime(year + (month == 12), (month % 12) + 1, 1)
    for fa in session.execute(select(FranchiseAgreement).where(FranchiseAgreement.active == True)).scalars().all():  # noqa: E712
        shop = session.get(Shop, fa.shop_id)
        net = session.execute(
            select(func.coalesce(func.sum(Sale.total - Sale.tax), 0.0))
            .where(Sale.shop_id == fa.shop_id, Sale.created_at >= start,
                   Sale.created_at < end, Sale.status == "completed")).scalar() or 0.0
        royalty = round(net * fa.royalty_pct / 100.0 + fa.fixed_monthly, 2)
        marketing = round(net * fa.marketing_pct / 100.0, 2)
        rows.append({"agreement": fa, "shop": shop, "net_sales": round(net, 2),
                     "royalty": royalty, "marketing": marketing})
    return rows


# ----------------------------------------------------------------- supplier scorecard
def supplier_scorecard(session: Session, months: int = 6) -> list[dict]:
    """Order value, PO volume and delivery pace per supplier from PO history."""
    from ..models import GRN, PurchaseOrder, Supplier
    since = datetime.utcnow() - timedelta(days=30 * months)
    out = []
    for sup in session.execute(select(Supplier).order_by(Supplier.name)).scalars().all():
        pos = session.execute(select(PurchaseOrder).where(
            PurchaseOrder.supplier_id == sup.id, PurchaseOrder.created_at >= since)).scalars().all()
        if not pos:
            continue
        po_by_id = {po.id: po for po in pos}
        grns = session.execute(select(GRN).where(GRN.po_id.in_(list(po_by_id.keys())))).scalars().all()
        lead_days = [max((g.received_date - po_by_id[g.po_id].created_at).days, 0)
                     for g in grns if g.po_id in po_by_id and g.received_date and po_by_id[g.po_id].created_at]
        lead = round(sum(lead_days) / len(lead_days), 1) if lead_days else 0.0
        value = sum(po.total for po in pos)
        out.append({"supplier": sup, "orders": len(pos), "receipts": len(grns),
                    "lead_days": lead, "value": round(value, 2)})
    return sorted(out, key=lambda r: -r["value"])


# ----------------------------------------------------------------- reorder intelligence
def predicted_stockouts(session: Session, horizon_days: int = 60) -> list[dict]:
    """Velocity-based stock-out prediction per shop using the stock ledger."""
    from ..models import Product, Sale, SaleLine, StockMove
    days = 30
    since = datetime.utcnow() - timedelta(days=days)
    out = []
    shops = session.execute(select(StockMove.shop_id).distinct()).scalars().all()
    for shop_id in shops:
        moves = session.execute(select(StockMove).where(StockMove.shop_id == shop_id)).scalars().all()
        on_hand: dict[int, float] = {}
        for m in moves:
            on_hand[m.product_id] = on_hand.get(m.product_id, 0.0) + m.qty
        sold = dict(session.execute(
            select(SaleLine.product_id, func.coalesce(func.sum(SaleLine.qty), 0.0))
            .join(Sale, SaleLine.sale_id == Sale.id)
            .where(Sale.shop_id == shop_id, Sale.created_at >= since,
                   Sale.status == "completed")
            .group_by(SaleLine.product_id)).all())
        for pid, qty in on_hand.items():
            per_day = sold.get(pid, 0.0) / max(days, 1)
            if per_day <= 0 or qty <= 0:
                continue
            days_left = qty / per_day
            if days_left <= horizon_days:
                p = session.get(Product, pid)
                if not p or not p.active:
                    continue
                out.append({"product": p, "shop_id": shop_id, "qty": qty,
                            "per_day": round(per_day, 2), "days_left": round(days_left, 1),
                            "suggest_qty": round(max(per_day * horizon_days * 1.2 - qty, 1), 0)})
    return sorted(out, key=lambda r: r["days_left"])
