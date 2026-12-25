"""Double-entry accounting engine.

Every business event posts one balanced JournalEntry (sum of debits == credits,
validated). Standard postings:
  Sale:      AR/Cash dr; Sales income cr; tax cr; COGS dr / Inventory cr
  GRN:       Inventory dr; AP or GR/IR cr (+ landed cost allocation)
  Payment:   Cash/Bank dr; AP cr   (supplier)   |  AR cr; Cash dr (customer)
  Depreciation: Depreciation expense dr; Accumulated depreciation cr
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Account, JournalEntry, JournalLine, Shift
from .sync_capture import capture, txn


# Keep the shift requirement and cash-up calculation on the same set of postings.
COUNTER_CASH = ("advance", "advance_refund", "sale_payment", "refund", "credit_note", "order_cancel")


class ShiftRequired(Exception):
    """The customer cash movement must be retried after opening the shop drawer."""


def current_shift(session: Session, shop_id: int) -> Shift | None:
    return session.scalar(select(Shift).where(Shift.status == "open", Shift.shop_id == shop_id)
                          .order_by(Shift.id.desc()).limit(1))


def account_by_code(session: Session, code: str) -> Account:
    acc = session.execute(select(Account).where(Account.code == code)).scalar_one_or_none()
    if not acc:
        raise ValueError(f"account {code} missing")
    return acc


def post(
    session: Session,
    memo: str,
    lines: list[tuple],   # (account_code, debit, credit[, cost_center_id, cost_element_id])
    source: str = "manual",
    ref_type: str = "",
    ref_id: int = 0,
    ref_uuid: str = "",
    shop_id: int | None = None,
    date: datetime | None = None,
    user_id: int = 0,
    cost_center_id: int | None = None,
    cost_element_id: int | None = None,
    needs_shift: bool = True,          # False: money on a sales order, taken with or without a till shift
) -> JournalEntry:
    r_dr = round(sum(round(float(l[1]), 2) for l in lines), 2)
    r_cr = round(sum(round(float(l[2]), 2) for l in lines), 2)
    if abs(r_dr - r_cr) > 1e-6:
        raise ValueError("journal entry not balanced")
    # Inspect the actual cash leg, including split refunds. Applying deposits,
    # cancelling debt and recording a non-cash payment do not touch the till.
    if (needs_shift and (source in COUNTER_CASH or ref_type == "receivable")
            and any(code == "1100" and (dr or cr) for code, dr, cr, *_ in lines)
            and not session.info.get("generating_demo_history")):
        session.flush()
        if not shop_id or not current_shift(session, shop_id):
            raise ShiftRequired("Open a shift for this shop before taking or refunding cash. "
                                "Use the sales order or Point of Sale screen.")
    from .fiscal import ensure_open
    ensure_open(session, date or datetime.utcnow())
    with txn() as t:
        entry = JournalEntry(
            memo=memo, source=source, ref_type=ref_type, ref_id=ref_id,
            ref_uuid=ref_uuid, shop_id=shop_id, posted_by=user_id,
            date=date or datetime.utcnow(),
            number=f"JE-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}",
        )
        session.add(entry)
        session.flush()
        for line in lines:
            code, debit, credit = line[0], line[1], line[2]
            line_cc_override = line[3] if len(line) > 3 else None
            line_ce_override = line[4] if len(line) > 4 else None
            acc = account_by_code(session, code)
            # cost dimensions ride on expense/income lines only; fallback to
            # the entry-level defaults so every line stays analysable
            line_cc = cost_center_id if (cost_center_id is not None or
                                         acc.type in ("income", "expense")) else None
            line_ce = cost_element_id if (cost_element_id is not None or
                                          acc.type == "expense") else None
            if acc.type not in ("income", "expense"):
                line_cc, line_ce = None, None
            if line_cc_override is not None:
                line_cc = line_cc_override
            if line_ce_override is not None:
                line_ce = line_ce_override
            session.add(JournalLine(
                entry_id=entry.id, account_id=acc.id,
                debit=round(debit, 2), credit=round(credit, 2),
                shop_id=shop_id,
                cost_center_id=line_cc, cost_element_id=line_ce,
            ))
        session.flush()                      # make rows durable-visible pre-commit
        capture(session, entry, "insert", t)
    return entry


def trial_balance(session: Session, shop_id: int | None = None,
                  since: datetime | None = None, until: datetime | None = None):
    """Returns rows: code, name, type, debit_sum, credit_sum, balance."""
    from ..models import Account
    q = (
        session.query(
            Account.code, Account.name, Account.type,
            JournalLine.debit, JournalLine.credit,
        )
        .join(JournalLine, JournalLine.account_id == Account.id)
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
    )
    if shop_id is not None:
        q = q.filter(JournalLine.shop_id == shop_id)
    if since is not None:
        q = q.filter(JournalEntry.date >= since)
    if until is not None:
        q = q.filter(JournalEntry.date < until)
    rows = q.all()
    agg: dict[str, dict] = {}
    for code, name, type_, debit, credit in rows:
        r = agg.setdefault(code, {"code": code, "name": name, "type": type_,
                                  "debit": 0.0, "credit": 0.0})
        r["debit"] += debit or 0.0
        r["credit"] += credit or 0.0
    # Fold in OpeningBalance rows for the active/matching financial year (company-wide)
    if shop_id is None:
        from ..models import FinancialYear, OpeningBalance
        fy_q = select(FinancialYear)
        if since is not None:
            fy_q = fy_q.where(FinancialYear.start <= since, FinancialYear.end >= since)
        else:
            fy_q = fy_q.order_by(FinancialYear.start.asc())
        fy = session.execute(fy_q.limit(1)).scalar_one_or_none()
    else:
        fy = None
    if fy:
        ob_q = (
            session.query(Account.code, Account.name, Account.type, OpeningBalance.amount)
            .join(OpeningBalance, OpeningBalance.account_id == Account.id)
            .filter(OpeningBalance.fy_id == fy.id)
        )
        for code, name, type_, amt in ob_q.all():
            if not amt:
                continue
            r = agg.setdefault(code, {"code": code, "name": name, "type": type_,
                                      "debit": 0.0, "credit": 0.0})
            if amt > 0:
                if type_ in ("asset", "expense"):
                    r["debit"] += amt
                else:
                    r["credit"] += amt
            else:
                if type_ in ("asset", "expense"):
                    r["credit"] += -amt
                else:
                    r["debit"] += -amt
    out = []
    for r in agg.values():
        bal = r["debit"] - r["credit"]
        if r["type"] in ("asset", "expense"):
            out.append({**r, "balance": bal})
        else:
            out.append({**r, "balance": r["credit"] - r["debit"]})
    return sorted(out, key=lambda x: x["code"])


def pnl(session: Session, shop_id: int | None = None,
        since: datetime | None = None, until: datetime | None = None) -> dict:
    tb = trial_balance(session, shop_id, since=since, until=until)
    if shop_id is None:
        # head office selling to its own shops: its margin and what they paid cancel out
        from .shop_supply import INTERNAL
        own = [r for r in tb if r["code"] in INTERNAL]
        if abs(sum(r["debit"] - r["credit"] for r in own)) < 0.005:
            tb = [r for r in tb if r not in own]
    goods = sum(r["balance"] for r in tb if r["type"] == "income" and r["code"].startswith("40"))
    services = sum(r["balance"] for r in tb if r["type"] == "income" and r["code"].startswith("41"))
    other = sum(r["balance"] for r in tb if r["type"] == "income"
                and not (r["code"].startswith("40") or r["code"].startswith("41")))
    income = sum(r["balance"] for r in tb if r["type"] == "income")
    cogs = sum(r["balance"] for r in tb if r["type"] == "expense" and r["code"].startswith("50"))
    lab_fees = sum(r["balance"] for r in tb if r["type"] == "expense" and r["code"].startswith("51"))
    direct_cost = cogs + lab_fees
    opex_rows = [r for r in tb if r["type"] == "expense"
                 and not (r["code"].startswith("50") or r["code"].startswith("51"))]
    expense = sum(r["balance"] for r in tb if r["type"] == "expense")
    payroll_total = sum(r["balance"] for r in tb
                        if r["code"] in ("6000", "6050", "6400"))
    occupancy_total = sum(r["balance"] for r in tb
                          if r["code"] in ("6100", "6110", "6120", "6130", "6200"))
    gross_profit = income - direct_cost
    operating_profit = gross_profit - (expense - direct_cost)
    return {
        "goods_revenue": goods, "service_revenue": services,
        "other_income": other,
        "income": income, "cogs": cogs, "lab_fees": lab_fees,
        "direct_cost": direct_cost, "gross_profit": gross_profit,
        "gross_margin_pct": round(100 * gross_profit / income, 1) if income else 0.0,
        "payroll_total": payroll_total, "occupancy_total": occupancy_total,
        "opex_rows": opex_rows,
        "expense": expense - direct_cost,
        "operating_profit": operating_profit,
        "net_profit": income - expense,
        "rows": [r for r in tb if r["type"] in ("income", "expense")],
    }


def branch_pnl(session: Session, since: datetime | None = None,
               until: datetime | None = None) -> list[dict]:
    """Per-shop P&L summary for the consolidated view (HQ)."""
    from ..models import Shop
    shops = session.execute(select(Shop).order_by(Shop.id)).scalars().all()
    out = []
    for sh in shops:
        p = pnl(session, shop_id=sh.id, since=since, until=until)
        if abs(p["income"]) < 0.005 and abs(p["expense"]) < 0.005:
            continue
        out.append({"shop": sh, **p})
    return out


def balance_sheet(session: Session, shop_id: int | None = None,
                  since: datetime | None = None, until: datetime | None = None) -> dict:
    tb = trial_balance(session, shop_id, since=since, until=until)

    def sec(prefixes: tuple[str, ...]) -> list[dict]:
        return [r for r in tb if r["code"].startswith(tuple(prefixes))]

    current_assets = [r for r in tb if r["type"] == "asset"
                      and not r["code"].startswith("15")]
    fixed_assets = [r for r in tb if r["type"] == "asset"
                    and r["code"].startswith("15")]
    assets = sum(r["balance"] for r in tb if r["type"] == "asset")
    liabilities_rows = [r for r in tb if r["type"] == "liability"]
    equity_rows = [r for r in tb if r["type"] == "equity"]
    liab = sum(r["balance"] for r in liabilities_rows)
    equity = sum(r["balance"] for r in equity_rows)
    return {
        "assets": assets, "liabilities": liab, "equity": equity,
        "current_assets": current_assets,
        "current_assets_total": sum(r["balance"] for r in current_assets),
        "fixed_assets": fixed_assets,
        "fixed_assets_total": sum(r["balance"] for r in fixed_assets),
        "liability_rows": liabilities_rows,
        "equity_rows": equity_rows,
        "balance": assets - liab - equity,
        "rows": tb,
    }


# ------------------------------------------------------------------ costing
def cost_analysis(session: Session, since: datetime | None = None,
                  until: datetime | None = None) -> dict:
    """Direct vs indirect costs, per cost center and per cost element,
    with budget variance. Indirect elements carry an allocation basis;
    overhead is allocated to revenue centers pro-rata by that basis."""
    from ..models import (BudgetLine, CostCenter, CostElement, JournalEntry,
                          JournalLine, Sale)

    cc_rows = session.execute(select(CostCenter).where(CostCenter.active == True)).scalars().all()  # noqa: E712
    ce_rows = session.execute(select(CostElement).where(CostElement.active == True)).scalars().all()  # noqa: E712
    centers = {c.id: c for c in cc_rows}
    elements = {e.id: e for e in ce_rows}

    q = (
        session.query(
            JournalLine.cost_center_id, JournalLine.cost_element_id,
            JournalLine.debit, JournalLine.credit,
            Account.type,
        )
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .join(Account, JournalLine.account_id == Account.id)
    )
    if since is not None:
        q = q.filter(JournalEntry.date >= since)
    if until is not None:
        q = q.filter(JournalEntry.date < until)
    rows = q.all()

    # revenue per revenue-center (drives default allocation basis)
    rev_by_cc: dict[int | None, float] = {}
    for cc_id, ce_id, debit, credit, acc_type in rows:
        if acc_type == "income" and credit:
            rev_by_cc[cc_id] = rev_by_cc.get(cc_id, 0.0) + credit - (debit or 0.0)

    cost_by_cc: dict[int | None, float] = {}
    cost_by_ce: dict[int | None, dict] = {}
    for cc_id, ce_id, debit, credit, acc_type in rows:
        if acc_type != "expense":
            continue
        amt = (debit or 0.0) - (credit or 0.0)
        if amt <= 0:
            continue
        cost_by_cc[cc_id] = cost_by_cc.get(cc_id, 0.0) + amt
        el = cost_by_ce.setdefault(ce_id, {"amount": 0.0})
        el["amount"] += amt

    def _desc_ids(mapping: dict[int, int]) -> dict[int, list[int]]:
        """map parent_id -> all descendant ids (incl. self)."""
        children: dict[int | None, list[int]] = {}
        for i, obj in mapping.items():
            children.setdefault(getattr(obj, "parent_id", None), []).append(i)
        out: dict[int, list[int]] = {}

        def walk(pid: int | None, acc: list[int]) -> list[int]:
            for cid in children.get(pid, []):
                acc.append(cid)
                walk(cid, acc)
            return acc

        for i in mapping:
            out[i] = walk(i, [])
        return out

    cc_desc = _desc_ids(centers)
    ce_desc = _desc_ids(elements)

    # roll hierarchy: parent cost = own + children (assign at leaf, roll up)
    def roll(d: dict[int | None, float], desc: dict[int, list[int]],
             ids: dict) -> dict[int | None, float]:
        return {i: round(sum(d.get(j, 0.0) for j in ([i] + desc.get(i, []))), 2)
                for i in ids}

    cc_totals = roll({k: v for k, v in cost_by_cc.items() if k in centers}, cc_desc, centers)
    cc_revenue = {i: round(sum(rev_by_cc.get(j, 0.0) for j in [i] + cc_desc.get(i, [])), 2)
                  for i in centers}

    # element totals with direct/indirect split
    el_out = []
    total_indirect = 0.0
    for eid, el in cost_by_ce.items():
        obj = elements.get(eid)
        if not obj:
            continue
        amt = round(sum(cost_by_ce.get(j, {"amount": 0})["amount"]
                        for j in [eid] + ce_desc.get(eid, [])), 2)
        kind = obj.expense_kind
        if kind == "indirect":
            total_indirect += amt
        el_out.append({"code": obj.code, "name": obj.name, "kind": kind,
                       "basis": obj.allocation_basis, "amount": amt})
    el_out.sort(key=lambda r: r["code"])

    # allocate indirect overhead to revenue centers pro-rata by basis
    rev_centers = [c for c in cc_rows if c.center_type == "revenue"]
    basis: dict[int, float] = {}
    for c in rev_centers:
        b = 0.0
        if c.code in centers or True:
            b = cc_revenue.get(c.id, 0.0)
        basis[c.id] = b if b > 0 else 1.0  # avoid div0 when no revenue yet
    bsum = sum(basis.values()) or 1.0
    alloc_rows = []
    for c in rev_centers:
        share = basis[c.id] / bsum
        alloc = round(total_indirect * share, 2)
        direct = round(sum(v for k, v in cost_by_cc.items() if k == c.id), 2)
        rev = cc_revenue.get(c.id, 0.0)
        alloc_rows.append({
            "center": f"{c.code} {c.name}", "revenue": rev,
            "direct_cost": direct, "allocated_overhead": alloc,
            "full_cost": round(direct + alloc, 2),
            "margin": round(rev - direct - alloc, 2),
            "margin_pct": round((rev - direct - alloc) / rev * 100, 1) if rev else 0.0,
        })

    # budget vs actual (per center/account/month rows rolled to center)
    bud: dict[int, float] = {}
    for bl in session.execute(select(BudgetLine)).scalars():
        bud[bl.cost_center_id] = bud.get(bl.cost_center_id, 0.0) + (bl.amount or 0.0)
    bud_rows = []
    for c in cc_rows:
        b = round(bud.get(c.id, 0.0), 2)
        if not b:
            continue
        act = cc_totals.get(c.id, 0.0)
        bud_rows.append({"center": f"{c.code} {c.name}", "budget": b,
                         "actual": act, "variance": round(b - act, 2),
                         "used_pct": round(act / b * 100, 1) if b else 0.0})

    return {
        "centers": [{"id": c.id, "code": c.code, "name": c.name,
                     "type": c.center_type,
                     "cost": cc_totals.get(c.id, 0.0),
                     "revenue": cc_revenue.get(c.id, 0.0)} for c in cc_rows],
        "elements": el_out,
        "direct_total": round(sum(r["amount"] for r in el_out if r["kind"] == "direct"), 2),
        "indirect_total": round(total_indirect, 2),
        "allocation": alloc_rows,
        "budgets": bud_rows,
    }
