"""Phase 7 routers: accounting ops (recurring/recon/COA/tax settings),
management reporting (KPI/brands/budgets/productivity/P&L drill-down),
CRM ops (messages/birthdays/feedback/promotions), inventory ops
(stock counts/reorder), and admin (audit trail/backup)."""
from __future__ import annotations

import csv
import io
import json
import shutil
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_engine, get_main_session
from ..models import (Account, BankTx, Budget, ChangeLog, CommunicationLog,
                      Customer, CustomerFeedback, JournalEntry, JournalLine,
                      MessageLog, MessageTemplate, Payment, PriceChange,
                      Product, Promotion, RecurringJournal, Sale, Shop,
                      StockCount, StockMove, TaxSettings, User)
from ..services import accounting, phase7
from ..services.common import next_number
from ..services.sync_capture import capture, txn
from ..web import (redirect, render, parse_date, posted_shop_id, require_shop,
                   shop_context)

router = APIRouter()


def _month_start(month: str) -> datetime:
    return datetime.strptime(month, "%Y-%m")


# ==================================================================== 7C
@router.get("/recurring")
def recurring_page(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    rows = db.execute(select(RecurringJournal).order_by(RecurringJournal.name)).scalars().all()
    accounts = db.execute(select(Account).order_by(Account.code)).scalars().all()
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "recurring.html", {
        "user": user, "rows": rows, "accounts": accounts, "shops": shops,
        "page_title": "Recurring Journals"})


@router.post("/recurring")
async def recurring_create(request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    raw = str(form.get("lines", "") or "").strip()
    lines = []
    for ln in raw.splitlines():
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) == 3 and (parts[1] or parts[2]):
            lines.append([parts[0], float(parts[1] or 0), float(parts[2] or 0)])
    if not name or not lines:
        raise HTTPException(400, "name and at least one line (code,debit,credit) required")
    rj = RecurringJournal(
        name=name, memo=str(form.get("memo", "") or ""),
        day_of_month=int(form.get("day_of_month", 1) or 1),
        shop_id=int(form.get("shop_id") or 0) or None,
        lines_json=json.dumps(lines))
    db.add(rj)
    db.flush()
    capture(db, rj)
    db.commit()
    return redirect("/recurring")


@router.post("/recurring/{rid}/toggle")
def recurring_toggle(rid: int, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    rj = db.get(RecurringJournal, rid)
    if not rj:
        raise HTTPException(404)
    rj.active = not rj.active
    db.flush()
    capture(db, rj, "update")
    db.commit()
    return redirect("/recurring")


@router.post("/recurring/post-month")
async def recurring_post_month(request: Request, user=Depends(auth.require_user),
                               db: Session = Depends(get_main_session)):
    form = await request.form()
    month = str(form.get("month") or datetime.utcnow().strftime("%Y-%m"))
    posted = phase7.post_due_recurring(db, month, user_id=user.id)
    db.commit()
    return redirect("/recurring?posted=%d" % len(posted))


@router.get("/recon")
def recon_page(request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    rows = db.execute(select(BankTx).order_by(BankTx.tx_date.desc()).limit(200)).scalars().all()
    unmatched = sum(1 for r in rows if r.status == "unmatched")
    return render(request, "recon.html", {
        "user": user, "rows": rows, "unmatched": unmatched,
        "page_title": "Bank Reconciliation"})


@router.post("/recon/import")
async def recon_import(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    form = await request.form()
    raw = str(form.get("csv", "") or "").strip()
    count = 0
    for row in csv.reader(io.StringIO(raw)):
        if not row or row[0].strip().lower() in ("date", ""):
            continue
        try:
            when = datetime.fromisoformat(row[0].strip())
            amount = float(row[2])
        except (ValueError, IndexError):
            continue
        tx = BankTx(tx_date=when, description=row[1].strip() if len(row) > 1 else "",
                    amount=amount, reference=row[3].strip() if len(row) > 3 else "")
        db.add(tx)
        db.flush()
        capture(db, tx)
        count += 1
    db.commit()
    return redirect(f"/recon?imported={count}")


@router.get("/recon/{txid}")
def recon_match_page(txid: int, request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    tx = db.get(BankTx, txid)
    if not tx:
        raise HTTPException(404)
    cands = phase7.bank_recon_candidates(db, tx)
    return render(request, "recon_match.html", {
        "user": user, "tx": tx, "cands": cands,
        "page_title": "Match bank line"})


@router.post("/recon/{txid}/match/{payment_id}")
def recon_match(txid: int, payment_id: int, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    tx = db.get(BankTx, txid)
    pay = db.get(Payment, payment_id)
    if not tx or not pay:
        raise HTTPException(404)
    tx.matched_payment_id = pay.id
    tx.status = "matched"
    db.flush()
    capture(db, tx, "update")
    db.commit()
    return redirect("/recon")


@router.get("/coa")
def coa_page(request: Request, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session), q: str = ""):
    rows = db.execute(select(Account).order_by(Account.code)).scalars().all()
    if q:
        ql = q.lower()
        rows = [a for a in rows if ql in a.code.lower() or ql in a.name.lower()]
    TYPE_ORDER = ["asset", "liability", "equity", "income", "expense"]
    groups = [{"type": t, "rows": [a for a in rows if a.type == t]} for t in TYPE_ORDER]
    counts = {t: sum(1 for a in rows if a.type == t) for t in TYPE_ORDER}
    return render(request, "coa.html", {
        "user": user, "rows": rows, "groups": groups, "counts": counts,
        "q": q, "page_title": "Chart of Accounts"})


@router.post("/coa")
async def coa_create(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    form = await request.form()
    code = str(form.get("code", "")).strip()
    name = str(form.get("name", "")).strip()
    type_ = str(form.get("type", "expense"))
    if not code or not name or db.execute(select(Account).where(Account.code == code)).scalar_one_or_none():
        raise HTTPException(400, "code must be unique and non-empty")
    acc = Account(code=code, name=name, type=type_)
    db.add(acc)
    db.flush()
    capture(db, acc)
    db.commit()
    return redirect("/coa")


@router.get("/tax-settings")
def tax_settings_page(request: Request, user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    ts = db.execute(select(TaxSettings)).scalar_one_or_none()
    if not ts:
        ts = TaxSettings()
        db.add(ts)
    # self-heal NULLs left by the additive migration on older DBs
    if ts.next_tax_invoice_no is None:
        ts.next_tax_invoice_no = 1
    if ts.vat_rate is None:
        ts.vat_rate = 0.15
    if not ts.tax_invoice_prefix:
        ts.tax_invoice_prefix = "TINV"
    db.commit()
    return render(request, "tax_settings.html", {
        "user": user, "ts": ts, "page_title": "Tax Settings (ZATCA)"})


@router.post("/tax-settings")
async def tax_settings_save(request: Request, user=Depends(auth.require_user),
                            db: Session = Depends(get_main_session)):
    form = await request.form()
    ts = db.execute(select(TaxSettings)).scalar_one_or_none()
    if not ts:
        ts = TaxSettings()
        db.add(ts)
    ts.business_name = str(form.get("business_name", "") or "")
    ts.vat_number = str(form.get("vat_number", "") or "")
    ts.vat_rate = float(form.get("vat_rate", 0.15) or 0.15)
    ts.tax_invoice_prefix = str(form.get("tax_invoice_prefix", "TINV") or "TINV")
    db.flush()
    capture(db, ts, "update")
    db.commit()
    return redirect("/tax-settings")



# ---------------------------------------------------------------- referrals
@router.get("/referrals")
def referrals_page(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    from ..models import Referral
    rows = db.execute(
        select(Referral).order_by(Referral.created_at.desc()).limit(100)).scalars().all()
    customers = db.execute(select(Customer).order_by(Customer.name)).scalars().all()
    cust_map = {c.id: c for c in customers}
    return render(request, "referrals.html", {
        "user": user, "rows": rows, "customers": customers, "cust_map": cust_map,
        "page_title": "Customer Referrals"})


@router.post("/referrals")
async def referral_create(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    from ..models import Referral
    form = await request.form()
    referrer_id = int(form.get("referrer_id", 0) or 0)
    referred_id = int(form.get("referred_id", 0) or 0)
    if not referrer_id or not referred_id or referrer_id == referred_id:
        raise HTTPException(400, "two different customers required")
    ref = Referral(referrer_id=referrer_id, referred_id=referred_id,
                   reward_points=int(form.get("reward_points", 100) or 100),
                   note=str(form.get("note", "") or ""))
    db.add(ref)
    db.flush()
    capture(db, ref)
    db.commit()
    return redirect("/referrals")


@router.post("/referrals/{rid}/reward")
def referral_reward(rid: int, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    from ..models import Referral
    ref = db.get(Referral, rid)
    if not ref:
        raise HTTPException(404)
    if ref.status != "pending":
        return redirect("/referrals")
    ref.status = "rewarded"
    rc = db.get(Customer, ref.referrer_id)
    if rc:
        rc.loyalty_points = (rc.loyalty_points or 0) + (ref.reward_points or 0)
        capture(db, rc, "update")
    db.flush()
    capture(db, ref, "update")
    db.commit()
    return redirect("/referrals")


# ==================================================================== 7E
def _kpi_snapshot_safe(db: Session, days: int = 30) -> dict:
    """KPI snapshot for the dashboard; falls back to an empty frame when the
    optional service tables are missing."""
    try:
        return phase7.kpi_snapshot(db, days)
    except Exception:  # noqa: BLE001 — dashboard must never fail on KPI extras
        return {"days": days, "revenue": 0.0, "orders": 0, "avg_basket": 0.0,
                "exams": 0, "conversion_pct": 0.0, "trend": [],
                "top_products": [], "stock_bands": {"0-30d": 0.0, "31-90d": 0.0,
                                                    "91-180d": 0.0, "180d+": 0.0},
                "per_shop": []}


@router.get("/kpi")
def kpi_page(request: Request, days: int = 7, user=Depends(auth.require_user),
             db: Session = Depends(get_main_session)):
    # KPI dashboard merged into the main dashboard (printable); keep the old
    # URL alive for bookmarks.
    return redirect(f"/dashboard?days={days if days in (7, 30, 90) else 7}#kpi")


@router.get("/reports/brands")
def brand_margins_page(request: Request, months: int = 3,
                       user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    since = datetime.utcnow() - timedelta(days=30 * months)
    rows = phase7.margin_by_brand(db, since)
    return render(request, "brand_margins.html", {
        "user": user, "rows": rows, "months": months,
        "page_title": "Margins by Brand"})


@router.get("/reports/productivity")
def productivity_page(request: Request, months: int = 3,
                      user=Depends(auth.require_user),
                      db: Session = Depends(get_main_session)):
    since = datetime.utcnow() - timedelta(days=30 * months)
    rows = phase7.staff_productivity(db, since)
    return render(request, "productivity.html", {
        "user": user, "rows": rows, "months": months,
        "page_title": "Staff Productivity"})


@router.get("/reports/budgets")
def budgets_page(request: Request, month: str = "",
                 user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    month = month or datetime.utcnow().strftime("%Y-%m")
    rows = phase7.budget_vs_actual(db, month)
    accounts = db.execute(select(Account).where(Account.type == "expense")
                          .order_by(Account.code)).scalars().all()
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "budgets_report.html", {
        "user": user, "rows": rows, "month": month, "accounts": accounts,
        "shops": shops, "page_title": f"Budget vs Actual — {month}"})


@router.post("/reports/budgets")
async def budget_create(request: Request, user=Depends(auth.require_user),
                        db: Session = Depends(get_main_session)):
    form = await request.form()
    month = str(form.get("month") or datetime.utcnow().strftime("%Y-%m"))
    code = str(form.get("account_code", "") or "")
    amount = float(form.get("amount", 0) or 0)
    shop_id = int(form.get("shop_id") or 0) or None
    if code and amount > 0:
        b = Budget(month=month, account_code=code, amount=amount, shop_id=shop_id)
        db.add(b)
        db.flush()
        capture(db, b)
        db.commit()
    return redirect(f"/reports/budgets?month={month}")


@router.get("/pnl-detail")
def pnl_detail(request: Request, account: str = "", month: str = "",
               user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    """P&L drill-down: every journal line touching an account in a month."""
    if not account:
        return redirect("/accounting/pnl")  # pick the account there
    month = month or datetime.utcnow().strftime("%Y-%m")
    start = _month_start(month)
    end = datetime(start.year + (start.month == 12), (start.month % 12) + 1, 1)
    acc = db.execute(select(Account).where(Account.code == account)).scalar_one_or_none()
    if not acc:
        raise HTTPException(404, "account not found")
    rows = db.execute(
        select(JournalLine, JournalEntry).join(
            JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .where(JournalLine.account_id == acc.id,
               JournalEntry.date >= start, JournalEntry.date < end)
        .order_by(JournalEntry.date)).all()
    total = sum(jl.debit - jl.credit for jl, _ in rows)
    return render(request, "pnl_detail.html", {
        "user": user, "acc": acc, "rows": rows, "month": month,
        "total": round(total, 2), "page_title": f"{acc.code} {acc.name} — {month}"})


# ==================================================================== 7B/7K
@router.get("/messages")
def messages_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    templates_ = db.execute(select(MessageTemplate).order_by(MessageTemplate.code)).scalars().all()
    logs = db.execute(select(MessageLog, Customer)
                      .join(Customer, MessageLog.customer_id == Customer.id)
                      .order_by(MessageLog.created_at.desc()).limit(100)).all()
    customers = db.execute(select(Customer).where(Customer.active == True)  # noqa: E712
                           .order_by(Customer.name)).scalars().all()
    return render(request, "messages.html", {
        "user": user, "templates": templates_, "logs": logs,
        "customers": customers, "page_title": "Customer Messages",
        **shop_context(request, db, user, "msgForm")})


@router.post("/messages/templates")
async def template_create(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    form = await request.form()
    code = str(form.get("code", "")).strip()
    body = str(form.get("body", "") or "")
    if not code or not body:
        raise HTTPException(400, "code and body required")
    t = MessageTemplate(code=code, name=str(form.get("name", code) or code), body=body)
    db.add(t)
    db.flush()
    capture(db, t)
    db.commit()
    return redirect("/messages")


@router.post("/messages/send")
async def message_send(request: Request, user=Depends(auth.require_user),
                       db: Session = Depends(get_main_session)):
    """Send (queue) a message using a template; logs it for the shop node."""
    form = await request.form()
    cid = int(form.get("customer_id") or 0)
    tcode = str(form.get("template_code", "") or "")
    cust = db.get(Customer, cid)
    tmpl = db.execute(select(MessageTemplate).where(MessageTemplate.code == tcode)).scalar_one_or_none()
    if not cust or not tmpl:
        raise HTTPException(404, "customer/template not found")
    body = (tmpl.body or "")
    for _k, _v in (("{name}", cust.name or ""), ("{shop}", config.app_identity()["name"]),
                   ("{number}", getattr(cust, "phone", "") or ""), ("{total}", "")):
        body = body.replace(_k, str(_v))
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    ml = MessageLog(customer_id=cust.id, template_code=tmpl.code,
                    channel=cust.preferred_channel or "sms", body=body,
                    status="sent", shop_id=shop_id)
    db.add(ml)
    db.flush()
    capture(db, ml)
    cl = CommunicationLog(customer_id=cust.id, shop_id=shop_id, channel="message",
                          direction="out", note=body, staff_id=user.id)
    db.add(cl)
    db.flush()
    capture(db, cl)
    db.commit()
    return redirect("/messages")


@router.get("/birthdays")
def birthdays_page(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    today = datetime.utcnow()
    rows = []
    for c in db.execute(select(Customer).where(Customer.birth_date != None)).scalars().all():  # noqa: E711
        b = c.birth_date
        try:
            upcoming = b.replace(year=today.year)
        except ValueError:
            continue
        delta = (upcoming - today).days
        if -30 <= delta <= 30:
            rows.append({"cust": c, "in_days": delta, "next": upcoming})
    rows.sort(key=lambda r: abs(r["in_days"]))
    return render(request, "birthdays.html", {
        "user": user, "rows": rows, "page_title": "Birthdays & Anniversaries"})


@router.get("/promotions")
def promotions_page(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    rows = db.execute(select(Promotion).order_by(Promotion.created_at.desc())).scalars().all()
    products = db.execute(select(Product).order_by(Product.name)).scalars().all()
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "promotions.html", {
        "user": user, "rows": rows, "products": products, "shops": shops,
        "page_title": "Promotions & Offers"})


@router.post("/promotions")
async def promotion_create(request: Request, user=Depends(auth.require_user),
                           db: Session = Depends(get_main_session)):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "name required")
    ends = str(form.get("ends_on") or "")
    p = Promotion(
        name=name,
        shop_id=int(form.get("shop_id") or 0) or None,
        kind=str(form.get("kind", "percent")),
        value=float(form.get("value", 0) or 0),
        product_id=int(form.get("product_id") or 0) or None,
        starts_on=parse_date(form.get("starts_on"), datetime.utcnow()),
        ends_on=parse_date(ends) if ends else None)
    db.add(p)
    db.flush()
    capture(db, p)
    db.commit()
    return redirect("/promotions")


@router.post("/promotions/{pid}/end")
def promotion_end(pid: int, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    p = db.get(Promotion, pid)
    if not p:
        raise HTTPException(404)
    p.active = False
    p.ends_on = datetime.utcnow()
    db.flush()
    capture(db, p, "update")
    db.commit()
    return redirect("/promotions")


@router.get("/feedback")
def feedback_page(request: Request, user=Depends(auth.require_user),
                  db: Session = Depends(get_main_session)):
    rows = db.execute(select(CustomerFeedback, Customer)
                      .join(Customer, CustomerFeedback.customer_id == Customer.id)
                      .order_by(CustomerFeedback.created_at.desc()).limit(100)).all()
    avg = round(sum(r.rating for r, _ in rows) / len(rows), 2) if rows else 0.0
    customers = db.execute(select(Customer).where(Customer.active == True)  # noqa: E712
                           .order_by(Customer.name)).scalars().all()
    return render(request, "feedback.html", {
        "user": user, "rows": rows, "avg": avg, "customers": customers,
        **shop_context(request, db, user, "fbForm"),
        "page_title": "Customer Feedback"})


@router.post("/feedback")
async def feedback_create(request: Request, user=Depends(auth.require_user),
                          db: Session = Depends(get_main_session)):
    form = await request.form()
    cid = int(form.get("customer_id") or 0)
    rating = int(form.get("rating", 5) or 5)
    if cid and 1 <= rating <= 5:
        fb = CustomerFeedback(customer_id=cid, rating=rating,
                              comment=str(form.get("comment", "") or ""),
                              shop_id=posted_shop_id(request, db, user, form.get("shop_id")))
        db.add(fb)
        db.flush()
        capture(db, fb)
        db.commit()
    return redirect("/feedback")


# ==================================================================== 7J
@router.get("/counts")
def counts_page(request: Request, user=Depends(auth.require_user),
                db: Session = Depends(get_main_session)):
    rows = db.execute(select(StockCount).order_by(StockCount.id.desc()).limit(50)).scalars().all()
    return render(request, "counts.html", {
        "user": user, "rows": rows, **shop_context(request, db, user),
        "page_title": "Stock Counts"})


@router.post("/counts/new")
async def count_new(request: Request, user=Depends(auth.require_user),
                    db: Session = Depends(get_main_session)):
    form = await request.form()
    shop_id = posted_shop_id(request, db, user, form.get("shop_id"))
    sc = StockCount(number=next_number(db, StockCount, "CNT"), shop_id=shop_id,
                    created_by=user.id)
    db.add(sc)
    db.flush()
    capture(db, sc)
    db.commit()
    return redirect(f"/counts/{sc.id}")


@router.get("/counts/{cid}")
def count_view(cid: int, request: Request, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    sc = db.get(StockCount, cid)
    if not sc:
        raise HTTPException(404)
    if sc.rack:
        from .racks_rt import verified_page
        return verified_page(request, db, user, sc)
    lines = json.loads(sc.lines_json or "[]")
    if not lines and sc.status == "open":
        # prefill from system quantities for this shop
        products = db.execute(select(Product).where(Product.active == True)  # noqa: E712
                              .order_by(Product.name)).scalars().all()
        lines = []
        for p in products:
            sys_qty = float(db.execute(
                select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
                    StockMove.product_id == p.id, StockMove.shop_id == sc.shop_id)
            ).scalar() or 0.0)
            lines.append({"product_id": p.id, "name": p.name, "sku": p.sku,
                          "system_qty": sys_qty, "counted_qty": sys_qty,
                          "unit_cost": p.cost, "variance": 0.0})
    return render(request, "count_view.html", {
        "user": user, "sc": sc, "lines": lines, "shop": db.get(Shop, sc.shop_id),
        "page_title": f"Count {sc.number}"})


@router.post("/counts/{cid}/save")
async def count_save(cid: int, request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    form = await request.form()
    sc = db.get(StockCount, cid)
    if not sc or sc.status != "open":
        raise HTTPException(400, "count not open")
    if sc.rack:
        raise HTTPException(400, "This is a rack count: continue it on Verify Stock.")
    require_shop(user, sc.shop_id)
    old = json.loads(sc.lines_json or "[]")
    if old:
        lines = []
        for ln in old:
            raw = form.get(f"qty_{ln['product_id']}")
            counted = float(raw) if raw not in (None, "") else float(ln["counted_qty"])
            cost_raw = form.get(f"cost_{ln['product_id']}")
            cost = float(cost_raw) if cost_raw not in (None, "") else float(ln.get("unit_cost", 0))
            lines.append({**ln, "counted_qty": counted, "unit_cost": cost,
                          "variance": round(counted - float(ln["system_qty"]), 2)})
    else:
        # empty count: build lines from the submitted qty_<product_id> fields
        # (the view prefills from system quantities when lines_json is empty)
        from ..services.common import stock_map as _stock_map
        have = _stock_map(db, sc.shop_id)
        lines = []
        for key, raw in form.items():
            if not key.startswith("qty_") or raw in (None, ""):
                continue
            try:
                pid = int(key[4:])
                counted = float(raw)
            except ValueError:
                continue
            p = db.get(Product, pid)
            if not p:
                continue
            sys_qty = float(have.get(pid, 0.0))
            cost_raw = form.get(f"cost_{pid}")
            cost = float(cost_raw) if cost_raw not in (None, "") else float(p.cost or 0)
            lines.append({"product_id": pid, "name": p.name, "sku": p.sku,
                          "system_qty": sys_qty, "counted_qty": counted,
                          "unit_cost": cost,
                          "variance": round(counted - sys_qty, 2)})
    sc.lines_json = json.dumps(lines)
    sc.variance_value = round(sum(l["variance"] * l.get("unit_cost", 0) for l in lines), 2)
    db.flush()
    capture(db, sc, "update")
    db.commit()
    return redirect(f"/counts/{sc.id}")


@router.post("/counts/{cid}/post")
def count_post(cid: int, user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    sc = db.get(StockCount, cid)
    if not sc:
        raise HTTPException(404)
    if sc.status != "open":
        raise HTTPException(400, "already posted")
    if sc.rack:
        raise HTTPException(400, "This is a rack count: finish it on Verify Stock.")
    require_shop(user, sc.shop_id)
    sc.posted_at, sc.posted_by = datetime.utcnow(), user.id
    phase7.post_stock_count(db, sc, user_id=user.id)
    db.commit()
    return redirect(f"/counts/{sc.id}?posted=1")


@router.get("/reorder")
def reorder_page(request: Request, shop: int = 0, user=Depends(auth.require_user),
                 db: Session = Depends(get_main_session)):
    shop = shop or shop_context(request, db, user)["shop_id"]
    rows = phase7.reorder_suggestions(db, shop)
    shops = db.execute(select(Shop)).scalars().all()
    return render(request, "reorder.html", {
        "user": user, "rows": rows, "shops": shops, "shop_sel": shop,
        "page_title": "Reorder Suggestions"})


# ==================================================================== admin
@router.get("/audit")
def audit_page(request: Request, q: str = "", entity: str = "",
               user=Depends(auth.require_user),
               db: Session = Depends(get_main_session)):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    qy = select(ChangeLog).order_by(ChangeLog.seq.desc()).limit(200)
    if entity:
        qy = qy.where(ChangeLog.entity == entity)
    rows = db.execute(qy).scalars().all()
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in (r.entity or "").lower()
                or ql in (r.payload or "").lower()]
    entities = [e for (e,) in db.execute(
        select(ChangeLog.entity).distinct().order_by(ChangeLog.entity)).all()]
    return render(request, "audit.html", {
        "user": user, "rows": rows, "q": q, "entity": entity,
        "entities": entities, "page_title": "Audit Trail"})


@router.get("/backup")
def backup_download(user=Depends(auth.require_user)):
    """Download a snapshot of the current SQLite database."""
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    src = get_engine("main").url.database
    if not src or not shutil:
        raise HTTPException(404, "backup not available")
    buf = io.BytesIO()
    with open(src, "rb") as f:
        buf.write(f.read())
    buf.seek(0)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    return StreamingResponse(
        buf, media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=optiflow-backup-{stamp}.db"})
