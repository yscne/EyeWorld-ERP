"""Deterministic 3-month demo dataset for the layman tour.

Creates (all backdated): opening inventory, monthly supplier restocks,
~6-12 sales per day across every product type and the five services,
monthly operating expenses (with cost-center/cost-element dimensions),
monthly depreciation, plus a full optical-shop story: eye exams, contact
lens fits, warranties & claims, service tickets, lab jobs, insurance,
appointments, loyalty earn/redeem, refunds and a 3-month P&L arc
(modest profit → renovation loss → boom).

`generate(reset=True)` wipes the transactional ledger first (master data
is preserved) so demo data can be reloaded at any time.
"""
from __future__ import annotations

import random
import json
from datetime import datetime, timedelta

from sqlalchemy import select, text

from ..models import (Account, Appointment, Asset, ContactLensRx, Customer,
                      Doctor, EyeExam, GRN, InsuranceClaim,
                      InsuranceProvider, JournalEntry, LabJob, Product, Sale,
                      SaleLine, ServiceTicket, Supplier, Warranty, Staff)
from ..models import Base, Shop
from ..db import get_sessionmaker
from . import accounting, clinical, purchasing, sales
from .sync_capture import txn

SERVICES = ["SVC-EyeTest", "SVC-Consult", "SVC-Fitting", "SVC-Adjust", "SVC-FieldTest"]

# retail bundles that mirror how optical shops actually sell
BUNDLES = [
    ("full_pair",   [("FRM-RB3025", 1), ("LEN-BlueCut1.6", 2), ("ACC-Case", 1), ("ACC-Cloth", 1)], 9),
    ("progressive", [("FRM-OK8156", 1), ("LEN-Progressive", 2), ("ACC-Case", 1)], 5),
    ("premium",     [("FRM-GC2233", 1), ("LEN-Progressive", 2), ("SVC-Fitting", 1)], 2),
    ("premium2",    [("FRM-TF5208", 1), ("LEN-Progressive", 2), ("ACC-Case", 1)], 3),
    ("rimless",     [("FRM-ZG4400", 1), ("LEN-BlueCut1.6", 2), ("ACC-Cloth", 1)], 4),
    ("clubmaster",  [("FRM-RB5154", 1), ("LEN-BlueCut1.6", 2), ("ACC-Case", 1)], 7),
    ("kids",        [("FRM-KD1088", 1), ("LEN-BlueCut1.6", 2), ("ACC-Cloth", 1)], 6),
    ("sunglasses",  [("SUN-RB2140", 1), ("ACC-Cloth", 1)], 11),
    ("sunglasses2", [("SUN-OK9102", 1), ("ACC-Case", 1)], 7),
    ("contacts",    [("CL-AcuvueOasys", 1), ("SOL-Renu", 2)], 11),
    ("contacts2",   [("CL-Biofinity", 2), ("SOL-Renu", 1)], 7),
    ("lenses_only", [("LEN-BlueCut1.6", 2), ("SOL-Renu", 1)], 4),
    ("solution",    [("SOL-Renu", 3)], 4),
    ("exam_only",   [("SVC-EyeTest", 1)], 13),
    ("consult",     [("SVC-Consult", 1)], 5),
    ("adjust_only", [("SVC-Adjust", 1)], 15),
    ("fieldtest",   [("SVC-FieldTest", 1)], 4),
    ("exam_frame",  [("SVC-EyeTest", 1), ("FRM-RB3025", 1), ("LEN-BlueCut1.6", 2), ("ACC-Cloth", 1)], 9),
    ("fitting_cl",  [("SVC-Fitting", 1), ("CL-AcuvueOasys", 1), ("SOL-Renu", 1)], 6),
    ("accessory",   [("ACC-Case", 1), ("ACC-Cloth", 2)], 7),
]
_WEIGHTS = [w for _, _, w in BUNDLES]


def _ensure_accounts(db) -> None:
    """Ensure every COA row from seed exists (covers older databases)."""
    from ..seed import COA
    have = {c for (c,) in db.execute(select(Account.code)).all()}
    for code, name, type_ in COA:
        if code not in have:
            db.add(Account(code=code, name=name, type=type_))
    db.flush()


MASTER_TABLES = {
    "users", "sessions", "shops", "suppliers", "brands", "categories",
    "tax_rates", "products", "accounts", "staff", "customers", "patients", "cost_centers",
    "cost_elements", "doctors", "insurance_providers", "freelancers",
}


def reset_ledger(db=None) -> dict:
    """Wipe every transactional table, keep master data. Returns counts."""
    own = False
    if db is None:
        Session = get_sessionmaker("main")
        db = Session()
        own = True
    wiped = {}
    try:
        from ..models import Customer
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in MASTER_TABLES:
                continue
            res = db.execute(table.delete())
            wiped[table.name] = res.rowcount or 0
        for c in db.execute(select(Customer)).scalars():
            c.loyalty_points = 0
            c.loyalty_tier = "silver"
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return wiped


# expense dimension map: account -> (cost element code, cost center code)
EXPENSE_DIMS = {
    "6100": ("CE-Rent", "CC-SH1"),
    "6000": ("CE-Sal", "CC-HQ"),
    "6200": ("CE-Util", "CC-SH1"),
    "6400": ("CE-LB", "CC-LB"),
    "6600": ("CE-DR", "CC-CL"),
    "6500": ("CE-Mkt", "CC-HQ"),
    "6700": (None, "CC-SH1"),
}


def _dim_ids(db) -> dict[str, int]:
    from ..models import CostCenter, CostElement
    els = {e.code: e.id for e in db.execute(select(CostElement)).scalars()}
    ccs = {c.code: c.id for c in db.execute(select(CostCenter)).scalars()}
    return els, ccs


def _month_arc(months: list[datetime], now: datetime) -> list[dict]:
    """Per-month story knobs: sales multiplier + extra story expenses.

    Oldest month trades steadily; the next month is a renovation month
    (-30% traffic, renovation & relaunch costs); the newest is the
    post-launch boom (+45% traffic, extra lab fees, full expenses).
    """
    out = []
    n = len(months)
    for i, ms in enumerate(months):
        if n >= 3 and i == n - 3:
            out.append({"mult": 1.0, "extra": [], "memo": "steady trade"})
        elif n >= 2 and i == n - 2:
            out.append({"mult": 0.7, "extra": [("6700", 6800, "Shop renovation — paint, lighting, new displays"),
                                               ("6500", 2600, "Relaunch campaign (billboards, SMS)")],
                        "memo": "renovation month"})
        else:
            out.append({"mult": 1.45, "extra": [("6400", 2100, "Outsourced lens surfacing (rush jobs)")],
                        "memo": "post-launch boom"})
    return out


def _products(db) -> dict[str, Product]:
    return {p.sku: p for p in db.execute(select(Product)).scalars()}


def _month_starts(when: datetime, months: int) -> list[datetime]:
    """First day of each month from `months` months before `when` up to
    the current month (inclusive)."""
    first = when.replace(day=1, hour=9, minute=0, second=0, microsecond=0)
    starts = []
    y, m = first.year, first.month
    m -= months - 1
    while m < 1:
        m += 12
        y -= 1
    for _ in range(months):
        starts.append(datetime(y, m, 1))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return starts


def _end_of_month(d: datetime) -> datetime:
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(seconds=1)


DEMO_SHOP_NAMES = [
    ("SH01", "OptiFlow Corner — Main St"),
    ("SH02", "OptiFlow Mall — West Wing"),
    ("SH03", "OptiFlow Plaza — North"),
    ("SH04", "OptiFlow Al Nakheel"),
    ("SH05", "OptiFlow Corniche"),
    ("SH06", "OptiFlow Airport Road"),
]

FREELANCER_DEMO = [
    ("Omar Rashid", 0.03, "promotes contact lenses — Al Nakheel district"),
    ("Sara Maher", 0.025, "social-media promoter — sunglasses campaign"),
    ("Yusuf Ali", 0.02, "walks offices for corporate eyewear bundles"),
]


def has_sample_catalog(db) -> bool:
    """The trading-history generator sells the bundled sample SKUs."""
    skus = {sku for _, items, _ in BUNDLES for sku, _ in items}
    have = set(db.execute(select(Product.sku).where(
        Product.sku.in_(skus), Product.active == True)).scalars())  # noqa: E712
    return have == skus


def ensure_demo_shops(db, target: int = 6) -> list:
    """Create any missing demo shops (with cost centers + staff) so the chain
    has `target` branches; returns all active shops."""
    from ..models import CostCenter, Staff as SModel
    from .shops import ensure_shop
    existing = {s.code: s for s in db.execute(select(Shop)).scalars()}
    for code, name in DEMO_SHOP_NAMES[:target]:
        if code not in existing:
            shop = ensure_shop(db, name=name, code=code,
                               manager_name=f"Manager — {name.split('—')[-1].strip()}")
            # extra sales staff per new shop
            with txn():
                db.add(SModel(name=f"Sales — {shop.code}", role="sales", shop_id=shop.id,
                              commission_rate=0.02))
    # every branch in the demo chain gets a buyer (purchase commissions)
    all_shops = db.execute(select(Shop).where(Shop.active == True).order_by(Shop.id)).scalars().all()  # noqa: E712
    with txn():
        for sh in all_shops:
            has_buyer = db.execute(
                select(SModel.id).where(SModel.shop_id == sh.id,
                                        SModel.role == "purchaser")
                .limit(1)).scalar_one_or_none()
            if not has_buyer:
                db.add(SModel(name=f"Buyer — {sh.code}", role="purchaser",
                              shop_id=sh.id, commission_rate=0.01))
    return all_shops


def generate(months: int = 3, shop_id: int = 1, reset: bool = False,
             shops: int = 0) -> dict:
    """Populate the current node with `months` of trading history.

    reset=True wipes the transactional ledger first (master data kept),
    so the demo can be reloaded even on a node that already has sales.
    shops=N provisions the chain up to N branches before generating
    (default: keep whatever exists).
    """
    Session = get_sessionmaker("main")
    db = Session()
    # This dedicated session reconstructs historical transactions and shifts.
    db.info["generating_demo_history"] = True
    rng = random.Random(20240707)
    now = datetime.utcnow()
    stats = {"sales": 0, "grns": 0, "expenses": 0, "days": 0, "exams": 0,
             "tickets": 0, "labjobs": 0, "claims": 0, "warranties": 0,
             "appointments": 0, "refunds": 0, "clrx": 0, "quotes": 0,
             "pos": 0, "advances": 0, "credit_notes": 0, "counts": 0,
             "recurring": 0, "banktx": 0, "transfers": 0, "po": 0,
             "leaves": 0, "crm": 0, "asset_jobs": 0, "vouchers": 0}
    try:
        if not has_sample_catalog(db):
            raise ValueError("The sample products are not on this node, so a sample "
                             "trading history cannot be generated.")
        if reset:
            stats["reset"] = reset_ledger(db)
        elif db.execute(select(Sale).limit(1)).scalar_one_or_none():
            raise ValueError("sales already exist — use Reset & Reload to wipe the ledger first")
        _ensure_accounts(db)
        ensure_assets(db)
        shop_rows = ensure_demo_shops(db, target=shops) if shops else \
            db.execute(select(Shop).where(Shop.active == True).order_by(Shop.id)).scalars().all()  # noqa: E712
        # freelance promoters (external, no payroll)
        from ..models import Freelancer
        if not db.execute(select(Freelancer).limit(1)).scalar_one_or_none():
            for i, (nm, rate, note) in enumerate(FREELANCER_DEMO, 1):
                db.add(Freelancer(code=f"FL-{i:03d}", name=nm,
                                  commission_rate=rate, notes=note,
                                  phone=f"055-0000-{i:03d}"))
        db.commit()
        els, ccs = _dim_ids(db)
        products = _products(db)
        customers = db.execute(select(Customer).where(Customer.active == True)).scalars().all()  # noqa: E712
        real_custs = _expand_customers(db, rng, stats)
        real_custs = [c for c in real_custs if c.name != "Walk-in Customer"]
        doctors = db.execute(select(Doctor)).scalars().all()
        month_starts = _month_starts(now, months)
        arc = _month_arc(month_starts, now)
        start = month_starts[0]

        # ---- per-shop story: opening stock, daily trading, restocks,
        #      clinical/service/insurance activity — for EVERY branch
        all_staff = {}
        for sh in shop_rows:
            staff_here = db.execute(select(Staff).where(Staff.shop_id == sh.id,
                                                        Staff.active == True)).scalars().all()  # noqa: E712
            all_staff[sh.id] = staff_here

        promoters = db.execute(select(Freelancer).where(Freelancer.active == True)).scalars().all()  # noqa: E712

        for shop_obj in shop_rows:
            sid = shop_obj.id
            shop_staff = all_staff.get(sid) or []
            sellers = [s for s in shop_staff if s.role in ("sales", "manager", "optometrist")]
            buyers = [s for s in shop_staff if s.role == "purchaser"]

            # ---- opening stock
            lines = []
            for sku, p in products.items():
                if p.kind == "service":
                    continue
                open_qty = 60 if p.track_serial else 120
                lines.append({"product_id": p.id, "qty": open_qty,
                              "unit_cost": p.cost or 10.0})
            purchasing.receive_grn(db, po_id=None, supplier_id=1, shop_id=sid,
                                   lines=lines, landed_cost=850,
                                   note="Opening inventory", when=start,
                                   purchaser_id=buyers[0].id if buyers else None)
            stats["grns"] += 1

            # ---- daily trading (P&L story arc modulates volume per month)
            day = start
            while day < now - timedelta(hours=2):
                ms_idx = (day.year - start.year) * 12 + (day.month - start.month)
                knob = arc[min(ms_idx, len(arc) - 1)]
                if day.weekday() != 5:  # shops closed Fridays
                    base = rng.randint(5, 9) if day.weekday() in (4, 6) else rng.randint(7, 12)
                    n_sales = max(2, round(base * knob["mult"]))
                    for _ in range(n_sales):
                        name, bundle, _ = rng.choices(BUNDLES, weights=_WEIGHTS, k=1)[0]
                        items = []
                        # ~18% of invoices carry a negotiated line discount
                        # (5% regular promo, 10% staff/corporate) so finance
                        # sees discount combinations, not just list prices
                        disc_rate = rng.choices([0.0, 0.05, 0.10], [82, 12, 6], k=1)[0]
                        for sku, qty in bundle:
                            p = products.get(sku)
                            if not p:
                                continue
                            price = p.price
                            item = {"product_id": p.id, "qty": qty,
                                    "unit_price": price,
                                    "discount": round(price * qty * disc_rate, 2)}
                            # Phase-3: lens/contact-lens lines carry an Rx so
                            # receipts & sales views exercise the Rx columns
                            if p.kind in ("lens", "contact_lens") and rng.random() < 0.7:
                                sp = rng.choice([-1.0, -1.75, -2.5, 1.25, 2.0, -3.25])
                                cy = rng.choice([0.0, -0.5, -0.75])
                                item["rx"] = {
                                    "eye": rng.choice(["od", "os", "ou"]),
                                    "sph": sp, "cyl": cy,
                                    "axis": rng.choice([0, 15, 90, 175]),
                                    "add": 1.0 if rng.random() < 0.25 else None,
                                    "dia": 14.2 if p.kind == "contact_lens" else None,
                                    "bc": 8.6 if p.kind == "contact_lens" else None,
                                }
                            items.append(item)
                        if not items:
                            continue
                        roll = rng.random()
                        if roll > 0.93:
                            pays = [{"method": "credit", "amount": 0}]
                        else:
                            tender = rng.random()
                            if tender < 0.28:
                                pays = [{"method": "cash", "amount": 9999}]
                            elif tender < 0.62:
                                pays = [{"method": "card", "amount": 9999}]
                            elif tender < 0.78:
                                pays = [{"method": "upi", "amount": 9999}]
                            elif tender < 0.88:
                                pays = [{"method": "transfer", "amount": 9999}]
                            else:
                                pays = [{"method": "wallet", "amount": 9999}]
                        cust = rng.choice(customers)
                        hour = rng.randint(10, 21)
                        sale_when = day.replace(hour=hour, minute=rng.randint(0, 59))
                        # attribution: named seller on ~80% of sales,
                        # freelance promoter on ~12% of sales
                        seller = rng.choice(sellers) if sellers and rng.random() < 0.8 else None
                        promo = rng.choice(promoters) if promoters and rng.random() < 0.12 else None
                        try:
                            sales.create_sale(
                                db, shop_id=sid, cashier_id=1,
                                items=items, payments=pays,
                                customer_id=cust.id, when=sale_when,
                                seller_id=seller.id if seller else None,
                                freelancer_id=promo.id if promo else None,
                            )
                            stats["sales"] += 1
                        except ValueError:
                            pass  # out of stock — fine for a demo
                # ---- mid-month restock of every goods SKU
                if day.day in (9, 21):
                    restock = []
                    for sku, p in products.items():
                        if p.kind == "service":
                            continue
                        restock.append({"product_id": p.id,
                                        "qty": 30 if p.track_serial else 45,
                                        "unit_cost": p.cost or 10.0})
                    purchasing.receive_grn(db, po_id=None, supplier_id=rng.choice([1, 2, 3]),
                                           shop_id=sid, lines=restock,
                                           landed_cost=250, note="Restock delivery",
                                           when=day.replace(hour=8, minute=30),
                                           purchaser_id=buyers[0].id if buyers else None)
                    stats["grns"] += 1
                day += timedelta(days=1)
                stats["days"] += 1

            _build_finance_story(db, rng, now, sid, month_starts, arc, stats)
            _build_clinical_story(db, rng, now, sid, real_custs, doctors,
                                  products, stats)
            _build_service_story(db, rng, now, sid, products, stats)
            _build_insurance_story(db, rng, now, sid, real_custs, stats)

        _build_purchase_story(db, rng, shop_rows, products, now, month_starts, stats)
        _build_purchase_billing(db, rng, shop_rows, products, now, stats)
        _build_transfers(db, rng, shop_rows, products, now, stats)
        for shop_obj in shop_rows:
            _build_quotes(db, rng, shop_obj, real_custs, products,
                          all_staff.get(shop_obj.id) or [], now, stats)
            _build_shifts(db, rng, shop_obj, all_staff.get(shop_obj.id) or [], now, stats)
        _build_counts(db, rng, shop_rows, products, now, stats)
        _build_recurring(db, rng, now, stats)
        _build_recon(db, rng, now, stats)
        _build_vouchers(db, rng, shop_rows, real_custs, month_starts, now, stats)
        _build_advances_credits(db, rng, real_custs, shop_rows, now, stats)
        _build_sales_orders(db, rng, shop_rows, real_custs, products,
                            all_staff, now, stats)
        _build_damages(db, rng, shop_rows, products, now, stats)
        _build_crm_story(db, rng, shop_rows, real_custs, products, now, month_starts, stats)
        _build_medical_story(db, rng, shop_rows, real_custs, doctors, now, stats)
        _build_spectacle_rx(db, rng, shop_rows, real_custs, doctors, now, stats)
        _build_ops_story(db, rng, shop_rows, real_custs, products, now, stats)
        _build_hr_story(db, rng, now, stats)
        _build_asset_story(db, rng, now, stats)
        _build_asset_types(db, rng, now, stats)
        _build_franchise_story(db, rng, now, stats)

        _build_appointments(db, real_custs, doctors, stats)
        _refunds(db, rng, stats)
        _loyalty_redemption(db, stats)
        _seed_tax_settings(db)
        _build_budget_rows(db, rng, shop_rows, month_starts, stats)

        # ---- month-end expenses (+ per-month story expenses) + depreciation
        for i, ms in enumerate(month_starts):
            knob = arc[i]
            eom = min(_end_of_month(ms).replace(hour=23, minute=50),
                      now - timedelta(hours=1))
            # rent / electricity / marketing / petty categories now come from
            # detailed expense vouchers (_build_finance_story); salaries come
            # from payroll runs. Keep only the lines vouchers don't cover.
            monthly = [
                ("6400", 1250, "Lens lab surfacing & edging"),
                ("6600", 9500, "Doctor consultation fees (4 clinic days)"),
                ("6700", 480, "Misc supplies & bank charges"),
            ]
            for code, amount, memo in monthly + knob["extra"]:
                el_code, cc_code = EXPENSE_DIMS.get(code, (None, None))
                accounting.post(db, memo, [(code, amount, 0), ("1100", 0, amount)],
                                source="manual", date=eom, user_id=1,
                                cost_element_id=els.get(el_code) if el_code else None,
                                cost_center_id=ccs.get(cc_code) if cc_code else None)
                stats["expenses"] += 1
            # straight-line depreciation on active assets
            dep_total = 0.0
            for a in db.execute(select(Asset).where(Asset.status == "active")).scalars():
                if a.cost <= 0 or a.life_months <= 0:
                    continue
                m_dep = round((a.cost - a.salvage) / a.life_months, 2)
                remaining = a.cost - a.salvage - a.accumulated
                dep = min(m_dep, remaining)
                if dep <= 0:
                    continue
                a.accumulated = round(a.accumulated + dep, 2)
                dep_total += dep
            if dep_total > 0:
                accounting.post(db, f"Depreciation — {ms.strftime('%B %Y')}",
                                [("6300", dep_total, 0), ("1550", 0, dep_total)],
                                source="depreciation", date=eom, user_id=1)
                stats["expenses"] += 1

        _seed_budgets(db, month_starts[-1])
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return stats


# --------------------------------------------------------------- stories
def _build_clinical_story(db, rng, now, shop_id, custs, doctors, products, stats) -> None:
    """Eye exams + recalls + contact-lens fits across the trading period."""
    cl_sku = products.get("CL-AcuvueOasys")
    for i, c in enumerate(custs):
        days_ago = rng.randint(2, 85)
        when = now - timedelta(days=days_ago)
        doc = rng.choice(doctors) if doctors else None
        fields = {
            "od_sphere": rng.choice([-1.0, -1.5, -2.25, 0.75, 1.75, -3.5]),
            "od_cylinder": rng.choice([0, -0.5, -0.75]),
            "od_axis": rng.choice([0, 15, 90, 175, 180]),
            "os_sphere": rng.choice([-1.25, -2.0, -2.75, 0.5, 2.0, -3.0]),
            "os_cylinder": rng.choice([0, -0.25, -0.5]),
            "os_axis": rng.choice([5, 95, 170, 180]),
            "od_add": 1.0 if i % 3 == 0 else None,
            "os_add": 1.0 if i % 3 == 0 else None,
            "pd_distance": rng.choice([58.5, 60.0, 62.0, 63.5]),
            "pd_near": rng.choice([55.0, 56.5, 57.0]),
            "od_va": "20/20", "os_va": rng.choice(["20/20", "20/25"]),
            "od_iop": rng.choice([14, 15, 16, 21]),
            "os_iop": rng.choice([14, 15, 17, 20]),
            "vision_type": rng.choice(["normal", "normal", "blurred"]),
            "power_type": rng.choice(["myopia", "myopia", "hypermetropia",
                                      "astigmatism", "presbyopia"]),
            "colour_vision": "normal",
            "screen_hours": rng.randint(2, 10),
            "outdoor_hours": rng.randint(0, 4),
            "drives_night": bool(i % 4 == 0),
            "hist_diabetes": bool(i % 7 == 0),
        }
        exam = clinical.create_exam(db, customer_id=c.id, shop_id=shop_id,
                                    doctor_id=doc.id if doc else None,
                                    exam_date=when, fields=fields)
        stats["exams"] += 1
        # contact-lens fit for every third customer; one deliberately expired
        if i % 3 == 0 and cl_sku:
            months_valid = -1 if i == 3 else 12  # one expired CL Rx (red)
            issued = when if months_valid > 0 else when - timedelta(days=400)
            rx = ContactLensRx(
                customer_id=c.id, shop_id=shop_id, exam_id=exam.id,
                issued_on=issued,
                expires_on=issued + timedelta(days=max(months_valid, 12) * 30),
                od_brand="Acuvue Oasys", os_brand="Acuvue Oasys",
                od_bc=8.4, os_bc=8.4, od_dia=14.0, os_dia=14.0,
                od_power=fields["od_sphere"], os_power=fields["os_sphere"],
                wear_schedule="biweekly", fitter=doc.name if doc else "Optometrist",
            )
            db.add(rx)
            stats["clrx"] += 1


def _frame_sales(db) -> list[Sale]:
    """Completed sales that contain at least one tracked frame line."""
    out = []
    rows = db.execute(
        select(SaleLine, Sale).join(Sale, SaleLine.sale_id == Sale.id)
        .where(Sale.ref_sale_id == None, Sale.status != "refunded")  # noqa: E711
        .order_by(Sale.id)
    ).all()
    seen = set()
    for line, sale in rows:
        if sale.id in seen:
            continue
        if line.product_id and line.product_id <= 12 and line.qty == 1:
            out.append(sale)
            seen.add(sale.id)
    return out


def _build_service_story(db, rng, now, shop_id, products, stats) -> None:
    """Warranties on frame sales + claims + repair tickets + lab jobs."""
    frame_sales = _frame_sales(db)
    # register 12-month warranties on the most recent frame sales
    for sale in frame_sales[-10:]:
        w = Warranty(sale_id=sale.id, customer_id=sale.customer_id or 0,
                     shop_id=shop_id, kind="frame", months=12,
                     start_on=sale.created_at,
                     expires_on=sale.created_at + timedelta(days=365))
        db.add(w)
        stats["warranties"] += 1
    db.flush()
    # claim the two oldest warranties
    for w in db.execute(select(Warranty).order_by(Warranty.id)).scalars().all()[:2]:
        if w.expires_on and w.expires_on > now:
            w.status = "claimed"
            stats["claims"] += 0
    # service tickets: mostly free warranty adjustments, some paid repairs
    ticket_sales = frame_sales[-14:]
    for i, sale in enumerate(ticket_sales):
        warranty = i % 3 != 0
        tk = ServiceTicket(
            number=f"TCK-{1000 + i}", customer_id=sale.customer_id or 0,
            sale_id=sale.id, shop_id=shop_id,
            ticket_type=rng.choice(["adjustment", "adjustment", "screw",
                                    "nose_pad", "repair"]),
            description=rng.choice(["loose hinge — tightened & ultrasonic clean",
                                    "temple arm snapped — solder & re-plating",
                                    "nose pads replaced (comfort fit)",
                                    "squeaky hinge — lubricated",
                                    "frame realignment after drop"]),
            is_warranty=warranty, charge=0 if warranty else rng.choice([25, 40, 60]),
            technician=rng.choice(["Tech Bench 1", "Tech Bench 2"]),
            status="closed" if i < len(ticket_sales) - 3 else "ready",
            opened_at=sale.created_at + timedelta(days=rng.randint(10, 60)),
            closed_at=sale.created_at + timedelta(days=rng.randint(61, 75)),
        )
        db.add(tk)
        stats["tickets"] += 1
    # lab jobs for progressive/bifocal lens orders
    lab_rows = db.execute(
        select(SaleLine, Sale).join(Sale, SaleLine.sale_id == Sale.id)
        .order_by(Sale.id)
    ).all()
    prog_id = {p.id: p for p in db.execute(select(Product)).scalars()}
    jobs = 0
    for line, sale in lab_rows:
        p = prog_id.get(line.product_id)
        if not p or "Progressive" not in (p.name or "") and p.sku != "LEN-Progressive":
            continue
        if jobs >= 12:
            break
        age_days = (now - sale.created_at).days
        status = "delivered" if age_days > 21 else ("ready" if age_days > 5 else "surfaced")
        j = LabJob(
            number=f"JOB-{2000 + jobs}", customer_id=sale.customer_id or 0,
            sale_id=sale.id, shop_id=shop_id,
            rx_summary=f"R:{rng.uniform(-4,-1):.2f} L:{rng.uniform(-4,-1):.2f} ADD +1.00",
            lab_name=rng.choice(["in-store", "OptoTech Lab", "LensCraft Jeddah"]),
            status=status,
            created_at=sale.created_at + timedelta(hours=2),
            promised_on=sale.created_at + timedelta(days=7),
            ready_at=sale.created_at + timedelta(days=4) if status in ("ready", "delivered") else None,
            delivered_at=sale.created_at + timedelta(days=6) if status == "delivered" else None,
        )
        db.add(j)
        jobs += 1
        stats["labjobs"] += 1


def _build_insurance_story(db, rng, now, shop_id, custs, stats) -> None:
    providers = db.execute(select(InsuranceProvider)).scalars().all()
    if not providers:
        return
    states = [("paid", 2), ("approved", 2), ("rejected", 1), ("submitted", 1)]
    n = 0
    for status, count in states:
        for _ in range(count):
            if n >= len(custs):
                break
            c = custs[n]
            prov = providers[n % len(providers)]
            billed = rng.choice([850, 1200, 1450, 2100, 3200])
            claim = InsuranceClaim(
                number=f"CLM-{3000 + n}", provider_id=prov.id,
                customer_id=c.id, shop_id=shop_id,
                billed=float(billed),
                patient_share=round(billed * (1 - (prov.coverage_pct or 0)), 2),
                status=status,
                submitted_on=now - timedelta(days=20 - n),
                settled_on=now - timedelta(days=5) if status == "paid" else None,
                approved=float(billed) if status in ("paid", "approved") else None,
            )
            db.add(claim)
            n += 1
            stats["claims"] += 1


def _build_appointments(db, custs, doctors, stats) -> None:
    now = datetime.utcnow()
    # a full today in the diary: booked, in-progress and completed spread over the day
    today_shapes = [
        ("exam", "booked", 9, 30), ("exam", "in_progress", 10, 0),
        ("consult", "completed", 10, 30), ("fitting", "booked", 11, 0),
        ("pickup", "completed", 11, 30), ("exam", "booked", 12, 0),
        ("fieldtest", "booked", 14, 0), ("exam", "booked", 14, 30),
        ("fitting", "in_progress", 15, 0), ("consult", "booked", 15, 30),
        ("exam", "booked", 16, 0), ("pickup", "booked", 16, 30),
        ("exam", "booked", 17, 0), ("exam", "no_show", 17, 30),
    ]
    for i, (purpose, status, hh, mm) in enumerate(today_shapes):
        c = custs[i % len(custs)]
        slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        db.add(Appointment(customer_id=c.id, shop_id=1,
                           doctor_id=doctors[i % len(doctors)].id if doctors else None,
                           slot=slot, purpose=purpose,
                           reminder_channel="sms" if i % 2 else "whatsapp",
                           status=status))
        stats["appointments"] += 1
    for i, c in enumerate(custs[:6]):
        slot = now.replace(hour=10 + i, minute=0, second=0, microsecond=0) \
            + timedelta(days=1 + i % 6)
        db.add(Appointment(customer_id=c.id, shop_id=1,
                           doctor_id=doctors[i % len(doctors)].id if doctors else None,
                           slot=slot, purpose="exam",
                           reminder_channel="sms" if i % 2 else "whatsapp",
                           status="booked"))
        stats["appointments"] += 1
    # a few past completed appointments
    for i, c in enumerate(custs[6:9]):
        db.add(Appointment(customer_id=c.id, shop_id=1,
                           doctor_id=doctors[i % len(doctors)].id if doctors else None,
                           slot=now - timedelta(days=7 + i),
                           purpose="fitting", status="completed"))
        stats["appointments"] += 1
    # three months of diary history across shops: completed exams, cancellations
    # and no-shows, so utilization and recall reports have a real timeline
    import random as _rand
    _r = _rand.Random(77)
    if custs:
        for wk in range(2, 14):          # ~12 past weeks
            for k in range(_r.randint(1, 3)):
                c = _r.choice(custs)
                day = now - timedelta(days=wk * 7 + _r.randint(0, 6),
                                      hours=_r.randint(1, 6))
                if day.weekday() == 5:   # skip closed Fridays
                    continue
                purpose = _r.choice(["exam", "exam", "fitting", "consult", "pickup"])
                status = _r.choices(
                    ["completed", "completed", "no_show", "cancelled"],
                    [62, 8, 15, 15], k=1)[0]
                slot = day.replace(hour=_r.randint(9, 18), minute=_r.choice([0, 30]),
                                   second=0, microsecond=0)
                db.add(Appointment(customer_id=c.id, shop_id=1,
                                   doctor_id=doctors[_r.randrange(len(doctors))].id
                                   if doctors else None,
                                   slot=slot, purpose=purpose, status=status,
                                   reminder_channel=_r.choice(["sms", "whatsapp", "phone"])))
                stats["appointments"] += 1


def _refunds(db, rng, stats) -> None:
    """A few realistic refunds on recent completed sales."""
    recent = db.execute(
        select(Sale).where(Sale.ref_sale_id == None, Sale.status != "refunded")  # noqa: E711
        .order_by(Sale.id.desc()).limit(40)
    ).scalars().all()
    refunded = 0
    for sale in recent:
        if refunded >= 3:
            break
        if (sale.total or 0) <= 0:
            continue
        try:
            sales.refund_sale(db, sale.id, cashier_id=1)
            refunded += 1
        except ValueError:
            continue
    stats["refunds"] = refunded


def _loyalty_redemption(db, stats) -> None:
    """Top earner redeems part of the balance against a later purchase."""
    from ..models import LoyaltyEntry
    top = db.execute(
        select(Customer).where(Customer.loyalty_points > 300)
        .order_by(Customer.loyalty_points.desc()).limit(1)
    ).scalar_one_or_none()
    if not top:
        return
    sale = db.execute(
        select(Sale).where(Sale.customer_id == top.id, Sale.ref_sale_id == None)  # noqa: E711
        .order_by(Sale.id.desc()).limit(1)
    ).scalar_one_or_none()
    if not sale:
        return
    pts = min(500, top.loyalty_points)
    clinical.redeem_loyalty(db, top.id, pts, sale=sale, shop_id=sale.shop_id)
    stats["loyalty_redeemed"] = pts


def _seed_budgets(db, month_start: datetime) -> None:
    """Plan lines for the current month so Budget vs Actual has data."""
    from ..models import BudgetLine, CostCenter, Account
    cc = {c.code: c.id for c in db.execute(select(CostCenter)).scalars()}
    acc = {a.code: a.id for a in db.execute(select(Account)).scalars()}
    month = month_start.strftime("%Y-%m")
    plan = [
        ("CC-SH1", "6100", 8500), ("CC-SH1", "6200", 1500),
        ("CC-SH1", "6700", 800), ("CC-LB", "6400", 1500),
        ("CC-CL", "6600", 9000), ("CC-HQ", "6000", 22000),
        ("CC-HQ", "6500", 1500),
    ]
    for cc_code, acc_code, amount in plan:
        if cc_code in cc and acc_code in acc:
            db.add(BudgetLine(cost_center_id=cc[cc_code], account_id=acc[acc_code],
                              month=month, amount=float(amount)))


def ensure_assets(db=None) -> None:
    """Create a small asset register if the node has none."""
    own = False
    if db is None:
        Session = get_sessionmaker("main")
        db = Session()
        own = True
    try:
        if db.execute(select(Asset).limit(1)).scalar_one_or_none():
            return
        base = datetime.utcnow() - timedelta(days=95)
        db.add_all([
            Asset(tag="EQ-0001", name="Phoropter / Vision Tester", category="equipment",
                  shop_id=1, acquired_on=base, cost=38000, salvage=2000, life_months=60),
            Asset(tag="EQ-0002", name="Auto-Refractometer", category="equipment",
                  shop_id=1, acquired_on=base, cost=26000, salvage=1000, life_months=60),
            Asset(tag="FF-0001", name="Shop fittings & displays", category="furniture",
                  shop_id=1, acquired_on=base, cost=15000, salvage=0, life_months=36),
            Asset(tag="FF-0002", name="POS computers & printer", category="it",
                  shop_id=1, acquired_on=base, cost=7000, salvage=500, life_months=36),
        ])
        db.commit()
    finally:
        if own:
            db.close()


# --------------------------------------------------------------- finance story
def _build_finance_story(db, rng, now, shop_id, month_starts, arc, stats) -> None:
    """Phase-4 demo: operating expenses across shops/categories, petty-cash
    movements, payroll runs with payslips, and input-VAT-bearing vendor bills.
    Complements the existing month-end posting block with voucher-level detail."""
    from . import finance as fin

    shops = [s.id for s in db.execute(select(Shop).order_by(Shop.id)).scalars()]

    # ---- expense vouchers: rent / electricity / water / internet / welfare /
    #      transport / marketing / courier / repairs, per shop per month
    cats = [
        ("rent", (4000, 5200), 0.15, "Real Estate Co."),
        ("electricity", (600, 1100), 0.15, "Saudi Electricity Co."),
        ("water", (80, 160), 0.15, "National Water Co."),
        ("internet", (300, 450), 0.15, "STC"),
        ("welfare", (150, 420), 0, None),
        ("transport", (120, 300), 0, None),
        ("marketing", (200, 800), 0.15, "AdWorks"),
        ("courier", (40, 120), 0.15, "SMSA"),
        ("repairs", (100, 700), 0.15, "FixIt Services"),
    ]
    for i, ms in enumerate(month_starts):
        knob = arc[min(i, len(arc) - 1)]
        for sid in shops:
            for cat, (lo, hi), vat_r, vendor in cats:
                day = ms + timedelta(days=rng.randint(1, 26),
                                     hours=rng.randint(9, 18))
                if day > now - timedelta(hours=1):
                    continue
                amt = round(rng.uniform(lo, hi) * knob["mult"], 2)
                vat = round(amt * vat_r / (1 + vat_r), 2) if vat_r else 0.0
                with txn(f"demo-exp-{ms:%Y%m}-{sid}-{cat}"):
                    fin.create_expense(
                        db, shop_id=sid, category=cat, amount=amt,
                        pay_method=rng.choice(["bank", "cash", "card"]),
                        vendor=vendor or "", description=f"{cat.title()} — {ms:%B %Y}",
                        spent_on=day, user_id=1,
                        vat_rate=vat_r,
                    )
                stats["expenses"] += 1

    # ---- petty cash: monthly float top-up + small spends (tea, food, bus)
    for i, ms in enumerate(month_starts):
        for sid in shops[:2]:  # floats for first two branches
            fin.petty_topup(db, shop_id=sid, amount=1500,
                            note=f"Monthly float {ms:%b}", handled_by="Store Manager",
                            user_id=1, when=ms.replace(hour=8, minute=5))
            stats["expenses"] += 1
            for _ in range(rng.randint(8, 14)):
                day = ms + timedelta(days=rng.randint(0, 27), hours=rng.randint(9, 20))
                if day > now - timedelta(hours=1):
                    continue
                cat = rng.choice(["tea", "food", "bus", "courier", "stationery", "misc"])
                fin.petty_spend(db, shop_id=sid, category=cat,
                                amount=round(rng.uniform(8, 90), 2),
                                note={"tea": "Tea & water for clients",
                                      "food": "Staff lunch",
                                      "bus": "Bus fare errand",
                                      "courier": "Courier delivery",
                                      "stationery": "Printer paper",
                                      "misc": "Miscellaneous"}[cat],
                                handled_by=rng.choice(["Noura", "Sami", "Reem", "Faisal"]),
                                user_id=1, spent_on=day)
                stats["expenses"] += 1

    # ---- payroll runs for each full month
    for i, ms in enumerate(month_starts):
        month = f"{ms:%Y-%m}"
        eom = min(_end_of_month(ms), now - timedelta(hours=1))
        if eom <= ms:
            continue
        try:
            fin.run_payroll(db, month=month, shop_id=None, user_id=1,
                            when=eom.replace(hour=20, minute=0))
            stats["expenses"] += 1
        except ValueError:
            pass  # already ran for that month

    # ---- one supplier invoice on account (credit) with input VAT
    try:
        fin.create_expense(
            db, shop_id=shops[0], category="repairs",
            amount=round(rng.uniform(1200, 2400), 2), pay_method="credit",
            vendor="FixIt Services", description="Shopfront refurbishment — 30-day terms",
            spent_on=now - timedelta(days=6), user_id=1, vat_rate=0.15,
        )
        stats["expenses"] += 1
    except Exception:
        pass


# ===================== phase-9 stories: full combination coverage ====
def _expand_customers(db, rng, stats) -> list:
    """Widen the customer base with attribute combinations: acquisition
    source, tier, birthday, opt-in and preferred channel."""
    from ..models import Customer
    have = db.execute(select(Customer).where(Customer.code.like("DC-%"))).scalars().all()
    if len(have) >= 30:
        return have
    first = ["Aisha", "Rahul", "Meera", "Karthik", "Sneha", "Arjun", "Divya",
             "Faisal", "Lakshmi", "Nikhil", "Priya", "Sameer", "Anita", "Vikram",
             "Nadia", "Rohit", "Tanvi", "Imran", "Kavya", "Deepak", "Riya",
             "Sana", "Aditya", "Pooja", "Zaid", "Neha", "Manoj", "Farah",
             "Gopal", "Leila"]
    last = ["Menon", "Nair", "Khan", "Reddy", "Iyer", "Varma", "Shaikh",
            "Pillai", "Gupta", "Ansari", "Warrier", "Kaur"]
    channels = ["phone", "sms", "whatsapp", "email"]
    sources = ["walk_in", "walk_in", "referral", "camp", "online"]
    made = list(have)
    for i, fn in enumerate(first, len(have) + 1):
        code = f"DC-{i:03d}"
        if any(c.code == code for c in made):
            continue
        pts = rng.choice([0, 0, 120, 640, 1800, 5200])
        c = Customer(
            code=code, name=f"{fn} {rng.choice(last)}",
            phone=f"05{rng.randint(0, 9)}-{rng.randint(200, 999)}-{rng.randint(1000, 9999)}",
            email=f"{fn.lower()}.{rng.randint(1, 99)}@mail.example",
            notes=rng.choice(["", "", "Prefers anti-glare coatings",
                              "Sensitive to plastic frames", "Corporate bulk orders"]),
            credit_limit=rng.choice([0, 0, 1000, 2500]),
            loyalty_points=pts,
            loyalty_tier=("platinum" if pts >= 5000 else
                          "gold" if pts >= 1500 else "silver"),
            state="Kerala", source=rng.choice(sources),
            birth_date=datetime(rng.randint(1965, 2008), rng.randint(1, 12),
                                rng.randint(1, 28)),
            marketing_opt_in=rng.random() < 0.6,
            preferred_channel=rng.choice(channels),
        )
        db.add(c)
        made.append(c)
        stats["crm"] += 1
    db.flush()
    return made


def _build_purchase_story(db, rng, shop_rows, products, now, month_starts, stats) -> None:
    """Purchase orders in every lifecycle state: submitted (awaiting),
    partial, received, closed and one cancelled."""
    from . import purchasing
    from .sync_capture import txn
    goods = [p for p in products.values() if p.kind != "service"]
    for i, sh in enumerate(shop_rows):
        buyer = db.execute(select(Staff).where(
            Staff.shop_id == sh.id, Staff.role == "purchaser")
            .limit(1)).scalar_one_or_none()
        picks = rng.sample(goods, k=min(len(goods), rng.randint(3, 6)))
        lines = [{"product_id": p.id, "qty": rng.choice([10, 15, 20, 25]),
                  "unit_cost": p.cost or 10.0} for p in picks]
        po_when = month_starts[rng.randint(0, len(month_starts) - 1)].replace(
            day=rng.randint(2, 25), hour=10, minute=rng.randint(0, 59))
        if po_when > now - timedelta(hours=2):
            po_when = now - timedelta(days=rng.randint(3, 20))
        with txn(f"demo-po-{sh.id}-{i}"):
            po = purchasing.create_po(
                db, shop_id=sh.id, supplier_id=rng.choice([1, 2, 3]),
                user_id=buyer.id if buyer else 1, lines=lines,
                note=rng.choice(["Monthly replenishment", "Fast-mover top-up",
                                 "New collection order"]),
                expected=po_when + timedelta(days=rng.randint(5, 15)))
            po.order_date = po_when
            stats["po"] += 1
            if i % 5 == 4:
                po.status = "cancelled"
                continue
            if i % 5 == 0:
                continue                       # stays submitted (open order)
            full = i % 5 in (1, 2)
            recv = lines if full else lines[:max(1, len(lines) // 2)]
            purchasing.receive_grn(
                db, po_id=po.id, supplier_id=po.supplier_id, shop_id=sh.id,
                lines=recv, landed_cost=120,
                note="PO delivery",
                when=po.expected_date or po_when,
                purchaser_id=buyer.id if buyer else None)
            stats["grns"] += 1
            if full and i % 5 == 2:
                po.status = "closed"


def _build_quotes(db, rng, shop, custs, products, staff_here, now, stats) -> None:
    """Quotations in every state: open, won (some converted to sales),
    lost and expired — the top of the conversion funnel."""
    from ..models import Quotation, QuotationLine
    from . import pricing
    from . import sales
    from .sync_capture import txn
    sellers = [s for s in staff_here
               if s.role in ("sales", "manager", "optometrist")]
    frame_skus = [sku for sku, p in products.items()
                  if p.kind in ("frame", "sunglass")]
    lens = products.get("LEN-BlueCut1.6")
    if not frame_skus or not custs:
        return
    for i in range(4):
        made_days_ago = rng.randint(1, 80)
        when = now - timedelta(days=made_days_ago, hours=rng.randint(1, 8))
        sku = rng.choice(frame_skus)
        p = products[sku]
        ql = [{"p": p, "qty": 1}, {"p": lens, "qty": 2}] if lens else [{"p": p, "qty": 1}]
        amts = [pricing.amounts(l["qty"], l["p"].price or 0, 0, l["p"].tax_rate, True) for l in ql]
        sub, tax = round(sum(a["net"] for a in amts), 2), round(sum(a["tax"] for a in amts), 2)
        q = Quotation(number=f"QT-{shop.code}-{(shop.id * 100 + i):06d}",
                      shop_id=shop.id, customer_id=rng.choice(custs).id,
                      seller_id=sellers[0].id if sellers else None,
                      created_at=when,
                      valid_until=when + timedelta(days=rng.choice([7, 14, 30])),
                      subtotal=sub, tax=tax, total=round(sub + tax, 2),
                      note=rng.choice(["Progressive pair with AR coating",
                                       "Quoted per prescription",
                                       "Includes anti-reflective finish",
                                       "Corporate rate applied"]))
        db.add(q)
        db.flush()
        for l in ql:
            db.add(QuotationLine(quotation_id=q.id, product_id=l["p"].id,
                                 description=l["p"].name, qty=l["qty"],
                                 price=l["p"].price, discount=0.0,
                                 tax_rate=l["p"].tax_rate, incl_tax=True))
        stats["quotes"] += 1
        roll = rng.random()
        if roll < 0.45 and made_days_ago > 6:
            try:
                with txn(f"demo-quote-{q.id}"):
                    sale = sales.create_sale(
                        db, shop_id=shop.id, cashier_id=1,
                        items=[{"product_id": l["p"].id, "qty": l["qty"],
                                "unit_price": l["p"].price, "discount": 0.0}
                               for l in ql],
                        payments=[{"method": "credit", "amount": 0}],
                        customer_id=q.customer_id,
                        when=when + timedelta(days=2))
                q.status = "won"
                q.sale_id = sale.id
                stats["pos"] += 1
            except ValueError:
                q.status = "open"
        elif roll < 0.65:
            q.status = "won"       # won, awaiting collection/payment
        elif roll < 0.85:
            q.status = "lost"
        elif made_days_ago > 30:
            q.status = "expired"
        else:
            q.status = "open"


def _build_shifts(db, rng, shop, staff_here, now, stats) -> None:
    """POS cash-up shifts across the trading window, with small
    over/short variances (one notable shortage for the demo)."""
    from ..models import Shift
    cashiers = [s for s in staff_here
                if s.role in ("sales", "cashier", "manager")] or staff_here
    if not cashiers:
        return
    for d in range(3, 85, 11):
        opened = now - timedelta(days=d)
        if opened < now - timedelta(days=88):
            continue
        expected = 200.0 + rng.uniform(400, 1600)
        variance = rng.choice([0, 0.5, -0.5, 1.2, -1.5, 0, -22.0])
        db.add(Shift(shop_id=shop.id, cashier_id=cashiers[0].id,
                     opened_at=opened.replace(hour=9, minute=5),
                     closed_at=opened.replace(hour=21, minute=rng.randint(5, 40)),
                     opening_float=200.0,
                     expected_cash=round(expected, 2),
                     counted_cash=round(expected + variance, 2),
                     status="closed"))
        stats["pos"] += 1


def _build_counts(db, rng, shop_rows, products, now, stats) -> None:
    """Cycle counts with variance adjustments (posted) plus one open."""
    from ..models import StockCount, StockMove
    from sqlalchemy import func
    from .common import next_number
    from . import phase7
    for i, sh in enumerate(shop_rows[:4]):
        sc = StockCount(number=next_number(db, StockCount, "CNT"),
                        shop_id=sh.id,
                        count_date=now - timedelta(days=3 * (i + 1)),
                        created_by=1)
        db.add(sc)
        db.flush()
        lines = []
        for p in rng.sample(list(products.values()), k=min(8, len(products))):
            sys_qty = float(db.execute(
                select(func.coalesce(func.sum(StockMove.qty), 0.0)).where(
                    StockMove.product_id == p.id, StockMove.shop_id == sh.id)
            ).scalar() or 0.0)
            if sys_qty <= 0:
                continue
            counted = max(0.0, sys_qty + rng.choice([0, 0, 0, -1, 1, -2, 0.5]))
            lines.append({"product_id": p.id, "name": p.name, "sku": p.sku,
                          "system_qty": sys_qty, "counted_qty": counted,
                          "unit_cost": p.cost,
                          "variance": round(counted - sys_qty, 2)})
        sc.lines_json = json.dumps(lines)
        sc.variance_value = round(sum(l["variance"] * (l.get("unit_cost") or 0)
                                      for l in lines), 2)
        stats["counts"] += 1
        if i < 3:
            phase7.post_stock_count(db, sc, user_id=1)
            sc.status = "posted"


def _build_recurring(db, rng, now, stats) -> None:
    """Recurring journal templates + two posted months (rent, internet,
    accounting retainer)."""
    from ..models import RecurringJournal
    from . import phase7
    from .sync_capture import txn
    if not db.execute(select(RecurringJournal).limit(1)).scalar_one_or_none():
        templates = [
            ("Shop rent — Main St", "Monthly shop rent", 1,
             [["6100", 4500, 0], ["1100", 0, 4500]]),
            ("Internet & phone", "STC fiber + mobiles", 5,
             [["6700", 350, 0], ["1100", 0, 350]]),
            ("Accounting retainer", "External accountant", 28,
             [["6600", 600, 0], ["1100", 0, 600]]),
        ]
        for name, memo, dom, lines in templates:
            with txn(f"demo-recurring-{name[:12]}"):
                db.add(RecurringJournal(name=name, memo=memo, day_of_month=dom,
                                        lines_json=json.dumps(lines)))
            stats["recurring"] += 1
    db.flush()  # session autoflush is off — make templates visible to SELECT
    for back in (2, 1):
        month = (now - timedelta(days=30 * back)).strftime("%Y-%m")
        for _ in phase7.post_due_recurring(db, month, user_id=1):
            stats["recurring"] += 1


def _build_recon(db, rng, now, stats) -> None:
    """Bank statement lines: card/transfer takings matched, a few
    unmatched (supplier debits, fees) for the reconciliation screen."""
    from ..models import BankTx, Payment
    from .sync_capture import txn
    matched_payments = db.execute(
        select(Payment).where(Payment.method.in_(["card", "transfer", "upi"]))
        .order_by(Payment.id.desc()).limit(20)).scalars().all()
    rng.shuffle(matched_payments)
    n_stmt = 0
    for pay in matched_payments[:9]:
        sale = db.get(Sale, pay.sale_id) if pay.sale_id else None
        if not sale:
            continue
        with txn(f"demo-banktx-{pay.id}"):
            db.add(BankTx(
                tx_date=sale.created_at + timedelta(days=1),
                description=f"POS settlement {sale.number}",
                amount=round(pay.amount * 0.985, 2),  # MDR fee deduction
                reference=sale.number or "",
                matched_payment_id=pay.id, status="matched",
                shop_id=sale.shop_id))
        n_stmt += 1
    for i, (desc, amt) in enumerate([
            ("Supplier debit — Vision Distributors", -2380.0),
            ("Bank charges — POS MDR monthly", -146.5),
            ("Utility autodebit — electricity", -640.0),
            ("Unidentified credit — refund reversal", 88.0)]):
        with txn(f"demo-banktx-u{i}"):
            db.add(BankTx(tx_date=now - timedelta(days=rng.randint(2, 40)),
                          description=desc, amount=amt,
                          reference="", status="unmatched"))
        n_stmt += 1
    stats["banktx"] += n_stmt


def _build_purchase_billing(db, rng, shop_rows, products, now, stats) -> None:
    """Phase-12 demo: supplier invoices against received goods — PO-linked
    and free-form, credit and cash, with discounts/charges/VAT — plus
    supplier payments (partial then full) so payables age realistically."""
    from . import purchasing
    from .sync_capture import txn
    from ..models import (PurchaseOrder, PurchaseInvoice, Payable, GRN,
                          GRNLine)
    goods = [p for p in products.values() if p.kind != "service"]
    if not goods:
        return
    # 1) bill every received-but-unbilled GRN chain, alternating credit/cash
    grns = db.execute(select(GRN).order_by(GRN.id)).scalars().all()
    made_cash = 0
    for i, grn in enumerate(grns):
        already = db.execute(select(PurchaseInvoice).where(
            PurchaseInvoice.grn_id == grn.id)).scalars().first()
        if already:
            continue
        glines = db.execute(select(GRNLine).where(
            GRNLine.grn_id == grn.id)).scalars().all()
        if not glines:
            continue
        # GRN costs are VAT-inclusive (input VAT is extracted at GRN posting),
        # so supplier bills mirror them at tax_rate=0; only free-form bills
        # quoting ex-VAT prices carry an explicit tax_rate.
        lines = [{"product_id": l.product_id, "qty": l.qty,
                  "unit_cost": l.unit_cost, "tax_rate": 0,
                  "hsn_code": ""} for l in glines]
        mode = "cash" if (i + made_cash) % 4 == 3 else "credit"
        if mode == "cash":
            made_cash += 1
        when = grn.received_date + timedelta(days=rng.randint(0, 3))
        if when > now - timedelta(hours=1):
            when = now - timedelta(days=rng.randint(1, 10))
        with txn(f"demo-pi-{grn.id}"):
            inv = purchasing.create_purchase_invoice(
                db, shop_id=grn.shop_id, supplier_id=grn.supplier_id,
                user_id=1, lines=lines,
                supplier_inv_no=f"SINV-{grn.id:05d}",
                supplier_inv_date=when, po_id=grn.po_id, grn_id=grn.id,
                discount=rng.choice([0, 0, 25, 50]),
                charges=rng.choice([0, 0, 40, 120]),
                note="Supplier bill for received goods",
                purchase_mode=mode, when=when)
            # backdate the doc row too
            inv.created_at = when
            inv.supplier_inv_date = when
        stats["purchase_invoices"] = stats.get("purchase_invoices", 0) + 1

    # 2) a couple of free-form (no GRN) credit invoices: expense-type buys
    for j in range(2):
        when = now - timedelta(days=rng.randint(5, 40))
        with txn(f"demo-pi-free-{j}"):
            purchasing.create_purchase_invoice(
                db, shop_id=shop_rows[0].id if shop_rows else 1,
                supplier_id=rng.choice([1, 2, 3]), user_id=1,
                lines=[{"product_id": goods[j % len(goods)].id, "qty": 1,
                        "unit_cost": 85.0, "tax_rate": 15}],
                supplier_inv_no=f"FREE-{j:04d}",
                supplier_inv_date=when, purchase_mode="credit",
                note="Direct buy without receipt", when=when)
        stats["purchase_invoices"] = stats.get("purchase_invoices", 0) + 1

    # 3) settle payables: every second open one in full, one partially
    open_pays = db.execute(select(Payable).where(
        Payable.status == "open").order_by(Payable.id)).scalars().all()
    for k, pay in enumerate(open_pays):
        if k % 2 == 0:
            continue
        inv = db.get(PurchaseInvoice, pay.invoice_id) if pay.invoice_id else None
        if not inv:
            continue
        part = k % 4 == 1
        amt = round(pay.amount / 2, 2) if part else pay.amount
        with txn(f"demo-pay-{pay.id}"):
            purchasing.pay_purchase_invoice(
                db, inv.id, amt,
                method=rng.choice(["bank", "cash"]), user_id=1,
                when=min(now - timedelta(days=rng.randint(1, 4)),
                         max(pay.due_date, inv.supplier_inv_date)))
        stats["supplier_payments"] = stats.get("supplier_payments", 0) + 1


def _build_sales_orders(db, rng, shop_rows, custs, products, staff_by_shop, now, stats) -> None:
    """Sales-order lifecycle demo: one completed with an order-scoped advance,
    one partially delivered (advance partially consumed), one open awaiting
    delivery — plus later settlements of credit invoices."""
    from ..models import SalesOrder, SalesOrderLine, Receivable
    from . import orders as order_svc
    goods = [p for p in products.values() if p.kind != "service"]
    if not goods or not custs:
        return
    for i, sh in enumerate(shop_rows[:3]):
        cust = rng.choice(custs)
        picks = rng.sample(goods, k=2)
        lines = [{"product_id": p.id, "qty": 1, "unit_price": p.price or 0,
                  "discount": 0} for p in picks]
        when = now - timedelta(days=rng.randint(12, 40), hours=rng.randint(1, 6))
        with txn(f"demo-so-{sh.id}-{i}"):
            so = order_svc.create_sales_order(
                db, shop_id=sh.id, customer_id=cust.id, lines=lines,
                user_id=1, note="Demo sales order")
            so.created_at = so.order_date = when
            stats["orders"] = stats.get("orders", 0) + 1
            if i in (0, 1):
                # advance scoped to this order: 50% on the completed one,
                # 25% on the partially delivered one
                adv_amt = round(so.total * (0.5 if i == 0 else 0.25), 2)
                order_svc.add_advance(db, shop_id=sh.id, customer_id=cust.id,
                                      amount=adv_amt, method="cash",
                                      note="Order deposit", user_id=1,
                                      order_id=so.id)
        if i in (0, 1):
            sl = db.execute(select(SalesOrderLine).where(
                SalesOrderLine.order_id == so.id)).scalars().all()
            qtys = {l.id: (l.qty if i == 0 else max(1, l.qty - 1)) for l in sl}
            with txn(f"demo-so-deliver-{sh.id}-{i}"):
                order_svc.deliver_order(db, so.id, qtys, user_id=1, when=when)
        # i == 2: stays open, awaiting delivery
    # ---- settle two open credit invoices later (partial + full)
    open_recs = db.execute(select(Receivable).where(
        Receivable.status != "paid").order_by(Receivable.id)).scalars().all()
    settled = 0
    for rec in open_recs:
        if settled >= 2:
            break
        if rec.amount <= 0:
            continue
        with txn(f"demo-settle-{rec.id}"):
            if settled == 0:
                order_svc.settle_receivable(
                    db, sale_id=rec.sale_id,
                    amount=round(rec.amount / 2, 2), method="cash",
                    reference="Demo part-payment", user_id=1,
                    when=now - timedelta(days=rng.randint(1, 5)))
            else:
                order_svc.settle_receivable(
                    db, sale_id=rec.sale_id, amount=rec.amount,
                    method="card", reference="Demo full settlement",
                    user_id=1, when=now - timedelta(days=rng.randint(1, 5)))
        settled += 1
        stats["settlements"] = stats.get("settlements", 0) + 1


def _build_damages(db, rng, shop_rows, products, now, stats) -> None:
    """Damage-register entries across shops (stock-adjusting, accounted)."""
    from ..models import Damage
    from . import damages as dmg_svc
    goods = [p for p in products.values() if p.kind != "service"]
    if not goods:
        return
    stories = [
        ("damaged", "Frame crushed in display restack"),
        ("lost", "Not found after monthly count"),
        ("damaged", "Lens chipped during edging"),
        ("expiry", "Solution bottle past expiry"),
    ]
    made = 0
    for sh in shop_rows[:2]:
        p = rng.choice(goods)
        reason, note = stories[made % len(stories)]
        try:
            with txn(f"demo-dmg-{sh.id}-{made}"):
                dmg_svc.record(db, product_id=p.id,
                               qty=float(rng.choice([1, 1, 2])), reason=reason,
                               note=note, shop_id=sh.id, user_id=1)
            made += 1
            stats["damages"] = stats.get("damages", 0) + 1
        except (ValueError, KeyError):
            continue  # no stock for that SKU — skip
    d = db.execute(select(Damage).where(Damage.status == "recorded")
                   .order_by(Damage.id.desc()).limit(1)).scalar_one_or_none()
    if d:
        try:
            with txn(f"demo-dmg-recover-{d.id}"):
                dmg_svc.recover(db, damage_id=d.id, user_id=1)
            stats["damages"] = stats.get("damages", 0) + 1
        except (ValueError, AttributeError, TypeError):
            pass


def _build_advances_credits(db, rng, custs, shop_rows, now, stats) -> None:
    """Customer advances (some applied) and formal GST credit notes."""
    from ..models import CreditNote, Customer, CustomerAdvance, Sale
    from . import accounting
    from .sync_capture import txn
    shops = [sh.id for sh in shop_rows] or [1]
    paying = [r[0] for r in db.execute(select(Sale.customer_id)
             .where(Sale.customer_id != None)  # noqa: E711
             .distinct().limit(40)).all() if r[0]]
    for i in range(6):
        c = (db.get(Customer, rng.choice(paying))
             if i < 2 and paying else rng.choice(custs))
        amt = float(rng.choice([100, 250, 500, 1000]))
        adv = CustomerAdvance(customer_id=c.id, shop_id=rng.choice(shops),
                              amount=amt, applied=0.0,
                              note=rng.choice(["Advance for progressive pair",
                                               "Deposit — rimless order",
                                               "Contact-lens annual plan",
                                               "Booking deposit for Rx sunglasses"]))
        if i < 2:
            sale = db.execute(select(Sale).where(Sale.customer_id == c.id)
                              .order_by(Sale.id.desc()).limit(1)).scalar_one_or_none()
            if sale:
                adv.applied = amt
                adv.sale_id = sale.id
        db.add(adv)
        stats["advances"] += 1
    recent = db.execute(select(Sale).where(Sale.ref_sale_id == None)  # noqa: E711
                        .order_by(Sale.id.desc()).limit(60)).scalars().all()
    made = 0
    for sale in recent:
        if made >= 4:
            break
        if not sale.total:
            continue
        amount = round(sale.total * rng.choice([0.15, 0.3, 0.5]), 2)
        tax_part = round(amount * sale.tax / sale.total, 2)
        shop = db.get(Shop, sale.shop_id)
        cn = CreditNote(shop_id=sale.shop_id, sale_id=sale.id,
                        customer_id=sale.customer_id,
                        reason=rng.choice(["Damaged frame returned",
                                           "Wrong lens power — remade",
                                           "Scratched lens on delivery",
                                           "Customer goodwill adjustment"]),
                        subtotal=round(amount - tax_part, 2), tax=tax_part,
                        total=amount,
                        refund_method=rng.choice(["cash", "card", "wallet"]))
        db.add(cn)
        db.flush()
        cn.number = f"CN-{shop.code if shop else 'SH'}-{cn.id:06d}"
        accounting.post(db, f"Credit note {cn.number} for sale {sale.number or sale.id}",
                        [("4050", amount, 0), ("1100", 0, amount)],
                        source="credit_note", user_id=1)
        made += 1
        stats["credit_notes"] += 1


def _build_transfers(db, rng, shop_rows, products, now, stats) -> None:
    """Inter-branch transfers: two received (both stock legs), one in
    transit."""
    from ..models import StockMove, Transfer, TransferLine
    from .common import next_number
    from .sync_capture import txn
    if len(shop_rows) < 2:
        return
    goods = [p for p in products.values() if p.kind != "service"]
    for i in range(3):
        src, dst = rng.sample(shop_rows, 2)
        picks = rng.sample(goods, k=min(3, len(goods)))
        when = now - timedelta(days=rng.randint(4, 30))
        tr = Transfer(number=next_number(db, Transfer, "TRF"),
                      from_shop=src.id, to_shop=dst.id,
                      sent_at=when, created_by=1,
                      note=rng.choice(["Rebalance fast movers",
                                       "Mall shop running low on sunglasses",
                                       "Pre-camp stock push"]))
        db.add(tr)
        db.flush()
        for p in picks:
            qty = float(rng.choice([2, 3, 5]))
            db.add(TransferLine(transfer_id=tr.id, product_id=p.id, qty=qty,
                                unit_cost=p.cost or 0))
            if i < 2:  # received
                db.add(StockMove(product_id=p.id, shop_id=src.id, qty=-qty,
                                 unit_cost=p.cost or 0, reason="transfer_out",
                                 ref_type="transfer", ref_id=tr.id,
                                 ref_uuid=tr.uuid, moved_at=when))
                db.add(StockMove(product_id=p.id, shop_id=dst.id, qty=qty,
                                 unit_cost=p.cost or 0, reason="transfer_in",
                                 ref_type="transfer", ref_id=tr.id,
                                 ref_uuid=tr.uuid, moved_at=when))
        if i < 2:
            tr.status = "received"
            tr.received_at = when + timedelta(days=1)
        stats["transfers"] += 1


def _build_crm_story(db, rng, shop_rows, custs, products, now, month_starts, stats) -> None:
    """Corporate accounts, camps + leads, referrals, feedback and CL
    subscriptions — the growth/CRM combination set."""
    from ..models import (Camp, CampLead, CorporateAccount,
                          ContactLensSubscription, Customer, CustomerFeedback,
                          Referral)
    shops = [sh.id for sh in shop_rows] or [1]
    if not db.execute(select(CorporateAccount).limit(1)).scalar_one_or_none():
        corps = []
        for name, kind, disc, days in [
                ("Al Noor Tech Holdings", "company", 0.12, 30),
                ("Crescent International School", "school", 0.08, 45),
                ("MedCare Hospital Group", "hospital", 0.10, 60)]:
            ca = CorporateAccount(name=name, kind=kind, discount_pct=disc,
                                  credit_days=days,
                                  contact_person=f"HR — {name.split()[0]}",
                                  phone=f"01-{rng.randint(200, 999)}-{rng.randint(1000, 9999)}",
                                  email=f"procurement@{name.split()[0].lower()}.example",
                                  address="Business district", state="Kerala")
            db.add(ca)
            corps.append(ca)
            stats["crm"] += 1
        db.flush()
        for c in rng.sample(custs, k=min(5, len(custs))):
            c.corporate_id = rng.choice(corps).id
    corps = db.execute(select(CorporateAccount)).scalars().all()
    if not db.execute(select(Camp).limit(1)).scalar_one_or_none():
        camp1 = Camp(name="Community vision screening — Corniche",
                     kind="community", shop_id=shops[0],
                     location="Corniche community hall",
                     start_date=now - timedelta(days=45),
                     end_date=now - timedelta(days=44), status="closed",
                     note="Free eye test camp with lens-order discount")
        camp2 = Camp(name="Corporate screening — Al Noor Tech",
                     kind="corporate", shop_id=shops[-1],
                     corporate_id=corps[0].id if corps else None,
                     location="Al Noor HQ auditorium",
                     start_date=now + timedelta(days=10),
                     end_date=now + timedelta(days=11), status="planned",
                     note="Employee benefits program")
        db.add_all([camp1, camp2])
        db.flush()
        stats["crm"] += 2
        for j, nm in enumerate(["Hussain Ali", "Mariam Yusuf", "Talal Salem",
                                "Noor Abdallah", "Jameel Hassan", "Rania Omar"]):
            lead = CampLead(camp_id=camp1.id, name=nm,
                            phone=f"055-{rng.randint(200, 999)}-{rng.randint(1000, 9999)}",
                            age=rng.randint(18, 65),
                            vision_note=rng.choice(["Myopia -1.5 both eyes",
                                                    "Presbyopia — needs readers",
                                                    "Normal vision",
                                                    "Astigmatism — refer"]),
                            referral_needed=j % 3 == 0)
            if j < 2:  # converted to customers
                newc = Customer(code=f"DC-C{j + 1:03d}", name=nm,
                                phone=lead.phone, source="camp")
                db.add(newc)
                db.flush()
                lead.customer_id = newc.id
            db.add(lead)
            stats["crm"] += 1
    if custs and not db.execute(select(Referral).limit(1)).scalar_one_or_none():
        for i in range(3):
            db.add(Referral(referrer_id=rng.choice(custs).id,
                            referred_id=rng.choice(custs).id,
                            reward_points=100,
                            status="rewarded" if i < 2 else "pending",
                            note="Family member — spectacles"))
            stats["crm"] += 1
    recent = db.execute(select(Sale).where(Sale.customer_id != None)  # noqa: E711
                        .order_by(Sale.id.desc()).limit(30)).scalars().all()
    comments = {5: ["Great service, quick pickup!", "Excellent frame selection",
                    "Optician was very helpful"],
                4: ["Good experience overall", "Slightly long wait for lenses"],
                3: ["Fine but crowded in the evening"]}
    for sale in rng.sample(recent, k=min(10, len(recent))):
        rating = rng.choices([5, 4, 3], [60, 30, 10], k=1)[0]
        db.add(CustomerFeedback(customer_id=sale.customer_id, sale_id=sale.id,
                                shop_id=sale.shop_id, rating=rating,
                                comment=rng.choice(comments[rating]),
                                created_at=sale.created_at + timedelta(days=1)))
        stats["crm"] += 1
    cl = products.get("CL-AcuvueOasys")
    if cl and custs:
        for i, st in enumerate(["active", "active", "paused", "cancelled"]):
            db.add(ContactLensSubscription(
                customer_id=rng.choice(custs).id, product_id=cl.id,
                shop_id=shops[i % len(shops)],
                cycle_months=1 if i % 2 == 0 else 3,
                qty_per_cycle=2,
                next_due=now + timedelta(days=rng.choice([-3, 5, 14, 30])),
                status=st, created_at=now - timedelta(days=40 + i * 10)))
            stats["crm"] += 1


def _build_medical_story(db, rng, shop_rows, custs, doctors, now, stats) -> None:
    """Clinic medicines/tests master + doctor-issued medical prescriptions
    (dosage lines), some linked to eye exams."""
    from ..models import (EyeExam, MedicalPrescription, MedicalPrescriptionLine,
                          Medicine)
    from .common import next_number
    from .sync_capture import capture
    if not custs:
        return
    shop_ids = [sh.id for sh in shop_rows] or [1]
    if not db.execute(select(Medicine).limit(1)).scalar_one_or_none():
        for nm, kind, form, strength in [
                ("Refresh Tears", "medicine", "drop", "0.5%"),
                ("Timolol Maleate", "medicine", "drop", "0.5%"),
                ("Moxifloxacin", "medicine", "drop", "0.5%"),
                ("Carboxymethylcellulose", "medicine", "drop", "1%"),
                ("Oral Antihistamine (Cetirizine)", "medicine", "tablet", "10mg"),
                ("Vitamin A & Lutein", "medicine", "capsule", "5000 IU"),
                ("Visual Field Test (HVF)", "test", "", ""),
                ("OCT Retinal Scan", "test", "", ""),
                ("Corneal Topography", "test", "", "")]:
            db.add(Medicine(name=nm, kind=kind, form=form, strength=strength))
        db.flush()
        stats["crm"] += 1
    meds = db.execute(select(Medicine).where(Medicine.active == True)).scalars().all()  # noqa: E712
    med_rows = [m for m in meds if m.kind == "medicine"]
    test_rows = [m for m in meds if m.kind == "test"]
    exams = db.execute(select(EyeExam).order_by(EyeExam.id.desc())
                       .limit(40)).scalars().all()
    if not med_rows or not db.execute(select(MedicalPrescription)
                                      .limit(1)).scalar_one_or_none() is None:
        pass
    existing_rx = db.execute(select(MedicalPrescription)
                             .limit(1)).scalar_one_or_none()
    if existing_rx:
        return
    diagnoses = ["Allergic conjunctivitis", "Dry eye syndrome",
                 "Computer vision syndrome", "Early presbyopia",
                 "Post-cataract review", "Suspected glaucoma — refer"]
    for i in range(8):
        exam = exams[i] if i < len(exams) else None
        cust_id = exam.customer_id if exam else rng.choice(custs).id
        doc = rng.choice(doctors) if doctors else None
        rx = MedicalPrescription(
            number=next_number(db, MedicalPrescription, "RX"),
            customer_id=cust_id, doctor_id=doc.id if doc else None,
            shop_id=rng.choice(shop_ids), exam_id=exam.id if exam else None,
            diagnosis=rng.choice(diagnoses),
            notes="Review after 2 weeks if symptoms persist",
            issued_on=(exam.exam_date if exam else
                       now - timedelta(days=rng.randint(5, 80))),
        )
        db.add(rx)
        db.flush()
        with txn(f"demo-medrx-{rx.number}"):
            capture(db, rx)
        n_lines = rng.randint(2, 3)
        for j in range(n_lines):
            if j == 0 and test_rows and rng.random() < 0.4:
                med = rng.choice(test_rows)
                ln = MedicalPrescriptionLine(
                    prescription_id=rx.id, medicine_id=med.id,
                    item_name=med.name, kind="test",
                    instructions="Report to be reviewed by optometrist", seq=j)
            else:
                med = rng.choice(med_rows)
                ln = MedicalPrescriptionLine(
                    prescription_id=rx.id, medicine_id=med.id,
                    item_name=med.name, kind="medicine",
                    dosage="1 drop" if med.form == "drop" else "1 tablet",
                    frequency=rng.choice(["2x daily", "3x daily", "at bedtime"]),
                    duration_days=rng.choice([7, 10, 14, 30]),
                    instructions="Both eyes" if med.form == "drop" else "After food",
                    seq=j)
            db.add(ln)
            with txn(f"demo-medrxln-{rx.id}-{j}"):
                capture(db, ln)
        stats["crm"] += 1


def _build_vouchers(db, rng, shop_rows, custs, month_starts, now, stats) -> None:
    """Phase-3 demo: money receipts against customer balances, supplier
    payments and cash->bank contras, posted as formal voucher documents."""
    from . import vouchers as vsvc
    if not custs:
        return
    shop_ids = [sh.id for sh in shop_rows] or [1]
    for i, ms in enumerate(month_starts):
        for sid in shop_ids:
            # one customer receipt mid-month (customer settles on account)
            day = ms + timedelta(days=rng.randint(10, 24), hours=rng.randint(10, 19))
            if day < now - timedelta(hours=1):
                try:
                    with txn(f"demo-vchr-rcpt-{ms:%Y%m}-{sid}"):
                        vsvc.create_voucher(
                            db, shop_id=sid, kind="receipt", mode="cash",
                            amount=round(rng.uniform(250, 2400), 2),
                            party_type="customer", party_id=rng.choice(custs).id,
                            note=f"Collection — {ms:%b %Y}",
                            counter_lines=[{"account": "1200",
                                            "amount": 0}],  # amount auto-filled
                            user_id=1, when=day)
                    stats["vouchers"] = stats.get("vouchers", 0) + 1
                except (ValueError, LookupError):
                    pass
            # one supplier payment near month end
            day2 = ms + timedelta(days=rng.randint(20, 28), hours=rng.randint(10, 17))
            if day2 < now - timedelta(hours=1):
                try:
                    with txn(f"demo-vchr-pmt-{ms:%Y%m}-{sid}"):
                        vsvc.create_voucher(
                            db, shop_id=sid, kind="payment", mode="bank",
                            amount=round(rng.uniform(1500, 9000), 2),
                            party_type="supplier", party_id=rng.choice([1, 2, 3]),
                            note=f"Supplier settlement — {ms:%b %Y}",
                            counter_lines=[{"account": "2100", "amount": 0}],
                            user_id=1, when=day2)
                    stats["vouchers"] = stats.get("vouchers", 0) + 1
                except (ValueError, LookupError):
                    pass
            # one cash -> bank deposit
            day3 = ms + timedelta(days=rng.randint(2, 9), hours=rng.randint(9, 12))
            if day3 < now - timedelta(hours=1):
                try:
                    with txn(f"demo-vchr-chnv-{ms:%Y%m}-{sid}"):
                        vsvc.create_voucher(
                            db, shop_id=sid, kind="contra", mode="cash",
                            to_mode="bank",
                            amount=round(rng.uniform(1000, 5000), 2),
                            note=f"Bank deposit — {ms:%b %Y}",
                            counter_lines=[], user_id=1, when=day3)
                    stats["vouchers"] = stats.get("vouchers", 0) + 1
                except (ValueError, LookupError):
                    pass


def _build_spectacle_rx(db, rng, shop_rows, custs, doctors, now, stats) -> None:
    """Spectacle prescriptions (customer 360 view + AI recommendations)."""
    from ..models import Prescription
    from .sync_capture import capture
    if not custs or db.execute(select(Prescription)
                               .limit(1)).scalar_one_or_none():
        return
    shop_ids = [sh.id for sh in shop_rows] or [1]
    for i, c in enumerate(rng.sample(custs, k=min(12, len(custs)))):
        sp = rng.choice([-1.0, -1.75, -2.5, 1.25, 2.0, -3.25])
        cy = rng.choice([0.0, -0.5, -0.75])
        rx = Prescription(
            customer_id=c.id, shop_id=rng.choice(shop_ids),
            optometrist=rng.choice(doctors).name if doctors else "Optometrist",
            right_sphere=sp, right_cylinder=cy, right_axis=rng.choice([0, 15, 90, 175]),
            right_add=1.0 if i % 4 == 0 else None,
            left_sphere=round(sp * 0.9, 2), left_cylinder=cy,
            left_axis=rng.choice([5, 95, 170, 180]),
            left_add=1.0 if i % 4 == 0 else None,
            pd=rng.choice([58.5, 60.0, 62.0, 63.5]),
            issued_on=now - timedelta(days=rng.randint(10, 200)),
            notes="Bring previous glasses at next visit")
        db.add(rx)
        db.flush()
        with txn(f"demo-rx-{rx.id}"):
            capture(db, rx)
        stats["crm"] += 1


def _build_ops_story(db, rng, shop_rows, custs, products, now, stats) -> None:
    """Back-office ops: approval rules & requests, follow-up tasks, message
    templates & logs, communication logs, promotions and price-change audit."""
    from ..models import (ApprovalRequest, ApprovalRule, CommunicationLog,
                          Customer, MessageLog, MessageTemplate, PriceChange,
                          Product, Promotion, Sale, Staff, TaskItem)
    from .sync_capture import capture
    shop_ids = [sh.id for sh in shop_rows] or [1]
    if not db.execute(select(ApprovalRule).limit(1)).scalar_one_or_none():
        with txn("demo-apprules"):
            db.add_all([
                ApprovalRule(name="Line discount over 10%", trigger="discount_pct",
                             comparator=">", threshold=10.0, approver_role="manager"),
                ApprovalRule(name="Refund over SAR 300", trigger="refund_amount",
                             comparator=">", threshold=300.0, approver_role="admin"),
                ApprovalRule(name="Credit sale without KYC", trigger="credit_sale",
                             comparator=">", threshold=0.0, approver_role="manager"),
            ])
            db.flush()
            for r in db.execute(select(ApprovalRule)).scalars():
                capture(db, r)
        stats["crm"] += 3
    if custs and not db.execute(select(ApprovalRequest)
                                .limit(1)).scalar_one_or_none():
        recent_sales = db.execute(select(Sale).where(Sale.customer_id != None)  # noqa: E711
                                  .order_by(Sale.id.desc()).limit(25)).scalars().all()
        samples = rng.sample(recent_sales, k=min(4, len(recent_sales)))
        for i, s in enumerate(samples):
            st = ["pending", "approved", "approved", "rejected"][i % 4]
            req = ApprovalRequest(
                rule_id=None, trigger="discount_pct" if i % 2 == 0 else "refund_amount",
                entity="sale" if i % 2 == 0 else "credit_note",
                entity_id=s.id, shop_id=s.shop_id, requested_by=1,
                amount=float(s.total or 0),
                detail=f"Invoice {s.number} — {rng.choice(['staff sale 15% off', 'corporate negotiated rate', 'goodwill refund'])}",
                status=st, decided_by=1 if st != "pending" else None,
                decided_at=(now - timedelta(days=rng.randint(1, 5))) if st != "pending" else None)
            db.add(req)
            db.flush()
            with txn(f"demo-appr-{req.id}"):
                capture(db, req)
            stats["crm"] += 1
    all_staff = db.execute(select(Staff)).scalars().all()
    if custs and not db.execute(select(TaskItem).limit(1)).scalar_one_or_none():
        plans = [
            ("Call — pickup reminder", "call", "high"),
            ("Collect outstanding dues", "dues", "high"),
            ("Warranty claim follow-up", "warranty", "normal"),
            ("Lab order delayed — inform customer", "order_delay", "normal"),
            ("Recall due — annual eye test", "appointment", "normal"),
            ("Birthday greeting this week", "other", "low"),
            ("Insurance resubmission docs", "other", "high"),
        ]
        for i, (title, kind, prio) in enumerate(plans):
            st = "done" if i in (1, 4) else "open"
            t = TaskItem(shop_id=rng.choice(shop_ids), title=title, kind=kind,
                         customer_id=rng.choice(custs).id,
                         assigned_to=rng.choice(all_staff).id if all_staff else None,
                         priority=prio,
                         due_date=now + timedelta(days=rng.randint(-10, 12)),
                         status=st,
                         note="Generated demo task", created_by=1)
            db.add(t)
            db.flush()
            with txn(f"demo-task-{t.id}"):
                capture(db, t)
            stats["crm"] += 1
    if not db.execute(select(MessageTemplate).limit(1)).scalar_one_or_none():
        with txn("demo-templates"):
            db.add_all([
                MessageTemplate(code="recall", name="Eye test recall",
                                body="Dear {name}, your annual eye test at {shop} is due. Reply to book."),
                MessageTemplate(code="ready", name="Order ready",
                                body="Hello {name}, your order {number} is ready for pickup at {shop}."),
                MessageTemplate(code="birthday", name="Birthday offer",
                                body="Happy Birthday {name}! Enjoy 15% off this week at {shop}."),
            ])
            db.flush()
            for t in db.execute(select(MessageTemplate)).scalars():
                capture(db, t)
        stats["crm"] += 3
        if custs:
            for i in range(10):
                cust = rng.choice(custs)
                tcode = rng.choice(["recall", "ready", "birthday"])
                body = {"recall": "annual eye test", "ready": "ready for pickup",
                        "birthday": "Happy Birthday!"}[tcode]
                ml = MessageLog(customer_id=cust.id, template_code=tcode,
                                channel=rng.choice(["sms", "whatsapp"]),
                                body=f"Dear {cust.name}, {body} — OptiFlow {rng.choice(shop_ids)}",
                                status=rng.choice(["sent", "sent", "sent", "queued", "failed"]),
                                shop_id=rng.choice(shop_ids),
                                created_at=now - timedelta(days=rng.randint(0, 25)))
                db.add(ml)
                db.flush()
                with txn(f"demo-msg-{ml.id}"):
                    capture(db, ml)
            stats["crm"] += 10
    if custs and not db.execute(select(CommunicationLog)
                                .limit(1)).scalar_one_or_none():
        notes = ["Called about pickup — will come tomorrow",
                 "WhatsApp reminder sent for annual test",
                 "Walk-in visit — discussed progressive options",
                 "Asked for quote on kids frames — follow up",
                 "Insurance documents collected over email"]
        for i in range(12):
            cl = CommunicationLog(customer_id=rng.choice(custs).id,
                                  shop_id=rng.choice(shop_ids),
                                  channel=rng.choice(["call", "whatsapp", "sms", "email", "visit"]),
                                  direction="out" if i % 3 else "in",
                                  note=rng.choice(notes),
                                  staff_id=rng.choice(all_staff).id if all_staff else None,
                                  created_at=now - timedelta(days=rng.randint(0, 40)))
            db.add(cl)
            db.flush()
            with txn(f"demo-comm-{cl.id}"):
                capture(db, cl)
        stats["crm"] += 12
    if not db.execute(select(Promotion).limit(1)).scalar_one_or_none():
        brands = db.execute(text("SELECT id FROM brands ORDER BY id LIMIT 3")).all()
        frame = next((p for p in db.execute(select(Product)).scalars()
                      if p.kind == "frame"), None)
        with txn("demo-promos"):
            db.add_all([
                Promotion(name="Summer sunglasses — 15% off", shop_id=None,
                          kind="percent", value=15.0,
                          brand_id=brands[1][0] if len(brands) > 1 else None,
                          starts_on=now - timedelta(days=10),
                          ends_on=now + timedelta(days=20)),
                Promotion(name="Kids frames — SAR 100 off", shop_id=shop_ids[0],
                          kind="fixed", value=100.0,
                          starts_on=now - timedelta(days=5),
                          ends_on=now + timedelta(days=25)),
                Promotion(name="Back-to-school lenses — 10% off (ended)",
                          shop_id=None, kind="percent", value=10.0,
                          starts_on=now - timedelta(days=90),
                          ends_on=now - timedelta(days=30), active=False),
            ])
            if frame:
                db.add(Promotion(name="Clearance — this model only", shop_id=None,
                                 kind="percent", value=20.0, product_id=frame.id,
                                 starts_on=now - timedelta(days=2),
                                 ends_on=now + timedelta(days=12)))
            db.flush()
            for p in db.execute(select(Promotion)).scalars():
                capture(db, p)
        stats["crm"] += 4
    if not db.execute(select(PriceChange).limit(1)).scalar_one_or_none():
        goods = [p for p in db.execute(select(Product)).scalars()
                 if p.kind != "service"][:8]
        for i, p in enumerate(goods):
            bump = 1.05 if i % 2 == 0 else 0.95
            old = round((p.price or 100) / bump, 2)
            pc = PriceChange(product_id=p.id, old_price=old,
                             new_price=float(p.price or 100),
                             reason=rng.choice(["Supplier price revision",
                                                "Promo rollback", "Cost inflation",
                                                "Quarterly price review"]),
                             user_id=1,
                             created_at=now - timedelta(days=rng.randint(15, 120)))
            db.add(pc)
            db.flush()
            with txn(f"demo-price-{pc.id}"):
                capture(db, pc)
        stats["crm"] += len(goods)


def _build_hr_story(db, rng, now, stats) -> None:
    """Leave requests in all workflow states + entitlement balances, staff
    documents (compliance register) and 45 days of attendance."""
    from ..models import (AttendanceDay, LeaveBalance, LeaveRequest, Staff,
                          StaffDocument, StaffLoan)
    from .sync_capture import capture, txn
    staff = db.execute(select(Staff)).scalars().all()
    if not staff:
        return
    year = now.year
    have_bal = {b.staff_id for b in db.execute(
        select(LeaveBalance).where(LeaveBalance.year == year)).scalars()}
    with txn("demo-leavebal"):
        for st in staff:
            if st.id in have_bal:
                continue
            bal = LeaveBalance(staff_id=st.id, year=year,
                               entitlement=float(rng.choice([21, 25, 30])))
            db.add(bal)
            db.flush()
            capture(db, bal)
    stats["leaves"] += 1
    if not db.execute(select(StaffDocument).limit(1)).scalar_one_or_none():
        doc_types = ["aadhaar", "passport", "certificate", "contract"]
        with txn("demo-docs"):
            for i, st in enumerate(staff):
                for j, dt in enumerate(doc_types[:rng.randint(1, 3)]):
                    expires = now + timedelta(days=rng.randint(-20, 400))
                    db.add(StaffDocument(
                        staff_id=st.id, doc_type=dt,
                        number=f"{dt[:3].upper()}-{st.id:03d}-{rng.randint(1000, 9999)}",
                        expires_on=expires))
        db.flush()
        for d in db.execute(select(StaffDocument)).scalars():
            capture(db, d)
        stats["leaves"] += 1
    if not db.execute(select(AttendanceDay).limit(1)).scalar_one_or_none():
        seen = set()
        with txn("demo-attendance"):
            for d in range(45):
                day = (now - timedelta(days=d)).replace(hour=0, minute=0,
                                                        second=0, microsecond=0)
                if day.weekday() == 4:  # Friday off
                    continue
                for st in staff:
                    if (st.id, day) in seen:
                        continue
                    roll = rng.random()
                    status = ("present" if roll < 0.86 else
                              "late" if roll < 0.93 else
                              "leave" if roll < 0.96 else "absent")
                    a = AttendanceDay(staff_id=st.id, day=day, status=status,
                                      minutes_late=rng.randint(5, 40) if status == "late" else 0,
                                      note="Traffic" if status == "late" else "")
                    seen.add((st.id, day))
                    db.add(a)
        db.flush()
        for a in db.execute(select(AttendanceDay).limit(400)).scalars():
            capture(db, a)
        stats["leaves"] += 1
    for i in range(6):
        st = rng.choice(staff)
        kind = rng.choice(["annual", "annual", "sick", "unpaid"])
        days = rng.choice([1, 2, 3, 5])
        start = now + timedelta(days=rng.randint(-30, 20))
        with txn(f"demo-leave-{i}"):
            db.add(LeaveRequest(
                staff_id=st.id, kind=kind, start_date=start,
                end_date=start + timedelta(days=days), days=float(days),
                status=rng.choice(["approved", "approved", "pending", "rejected"]),
                note={"annual": "Family vacation",
                      "sick": "Flu — medical note attached",
                      "unpaid": "Personal reasons"}[kind],
                decided_by=1 if rng.random() < 0.7 else None))
        stats["leaves"] += 1
    if not db.execute(select(StaffLoan).limit(1)).scalar_one_or_none():
        with txn("demo-loan"):
            db.add(StaffLoan(staff_id=staff[0].id, amount=1200.0,
                             monthly_installment=100.0, months=12,
                             paid_months=4, outstanding=800.0,
                             start_month=(now - timedelta(days=120)).strftime("%Y-%m"),
                             active=True))
        stats["leaves"] += 1


def _build_asset_story(db, rng, now, stats) -> None:
    """Asset maintenance jobs + calibration/AMC contracts for equipment."""
    from ..models import Asset, AssetCalibration, AssetMaintenance
    from .sync_capture import txn
    assets = db.execute(select(Asset).where(Asset.status == "active")).scalars().all()
    if not assets:
        return
    equip = [a for a in assets if any(
        k in (a.name or "").lower()
        for k in ("lensmeter", "slit lamp", "autorefractor", "phoropter",
                  "field", "tonometer", "equipment", "machine"))]
    if len(equip) < 2:
        equip = (equip + [a for a in assets if a not in equip])[:2]
    for i, a in enumerate(equip[:3]):
        with txn(f"demo-am-{i}"):
            db.add(AssetMaintenance(
                asset_id=a.id,
                performed_on=now - timedelta(days=rng.randint(10, 70)),
                description=rng.choice(["Preventive service & cleaning",
                                        "Calibration drift corrected",
                                        "Bulb replaced, optics aligned"]),
                cost=round(rng.uniform(80, 450), 2),
                vendor=rng.choice(["FixIt Services", "OptiTech Emirates",
                                   "VisionCare Technical"])))
        stats["asset_jobs"] += 1
    with txn("demo-amc"):
        db.add(AssetCalibration(
            asset_id=equip[0].id, kind="amc", vendor="OptiTech Emirates",
            last_done=now - timedelta(days=100),
            next_due=now + timedelta(days=65), cost=1500.0,
            certificate_no=f"AMC-{rng.randint(1000, 9999)}",
            note="Annual maintenance contract — quarterly visits"))
    with txn("demo-cal"):
        db.add(AssetCalibration(
            asset_id=equip[-1].id, kind="calibration",
            vendor="VisionCare Technical",
            last_done=now - timedelta(days=25),
            next_due=now + timedelta(days=160), cost=350.0,
            certificate_no=f"CAL-{rng.randint(1000, 9999)}",
            note="Annual calibration certificate issued"))
    stats["asset_jobs"] += 2


def _build_asset_types(db, rng, now, stats) -> None:
    """Depreciation-profile classes + tag existing assets to a type."""
    from ..models import AssetType
    from .sync_capture import capture
    if db.execute(select(AssetType).limit(1)).scalar_one_or_none():
        return
    with txn("demo-asset-types"):
        db.add_all([
            AssetType(name="Refraction equipment", life_months=84),
            AssetType(name="IT & POS hardware", life_months=36),
            AssetType(name="Shop fittings", life_months=48),
            AssetType(name="Vehicles", life_months=60),
        ])
        db.flush()
        for t in db.execute(select(AssetType)).scalars():
            capture(db, t)
    types = {t.name: t for t in db.execute(select(AssetType)).scalars()}
    mapping = {"equipment": "Refraction equipment", "it": "IT & POS hardware",
               "furniture": "Shop fittings"}
    with txn("demo-asset-type-link"):
        for a in db.execute(select(Asset)).scalars():
            tname = mapping.get((a.category or "").lower())
            if tname and not a.asset_type_id:
                a.asset_type_id = types[tname].id
                capture(db, a, "update")
    stats["crm"] += 1


def _build_franchise_story(db, rng, now, stats) -> None:
    """One franchised branch with royalty terms (Franchise & Royalties page)."""
    from ..models import FranchiseAgreement
    from .sync_capture import capture
    if db.execute(select(FranchiseAgreement).limit(1)).scalar_one_or_none():
        return
    shops = db.execute(select(Shop).where(Shop.active == True)  # noqa: E712
                       .order_by(Shop.id.desc())).scalars().all()
    if not shops:
        return
    fr = shops[0]
    with txn("demo-franchise"):
        fa = FranchiseAgreement(shop_id=fr.id,
                                franchisee_name=f"Al-Rehmani Optics LLC ({fr.code})",
                                royalty_pct=4.5, fixed_monthly=1500.0,
                                marketing_pct=1.0,
                                start_date=now - timedelta(days=300))
        db.add(fa)
        fr.is_franchise = True
        db.flush()
        capture(db, fa)
        capture(db, fr, "update")
    stats["crm"] += 1


def _seed_tax_settings(db) -> None:
    """Single-row tax configuration so GST/VAT pages work on fresh nodes."""
    from ..models import TaxSettings
    from .sync_capture import capture
    if db.execute(select(TaxSettings).limit(1)).scalar_one_or_none():
        return
    with txn("demo-taxsettings"):
        row = TaxSettings(vat_rate=0.15, tax_invoice_prefix="TINV",
                          next_tax_invoice_no=1,
                          business_name="OptiFlow Optical Retail",
                          vat_number="VAT-3000-4567-89")
        db.add(row)
        db.flush()
        capture(db, row)


def _build_budget_rows(db, rng, shop_rows, month_starts, stats) -> None:
    """Budget header rows (per shop per account) for the current month, so
    /reports/budgets shows the same plan as the BudgetLine seeding."""
    from ..models import Budget, CostCenter
    from .sync_capture import capture
    if db.execute(select(Budget).limit(1)).scalar_one_or_none():
        return
    cc = {c.code: c for c in db.execute(select(CostCenter)).scalars()}
    month = month_starts[-1].strftime("%Y-%m")
    plan = [
        ("CC-SH1", "6100", 8500), ("CC-SH1", "6200", 1500),
        ("CC-SH1", "6700", 800), ("CC-LB", "6400", 1500),
        ("CC-CL", "6600", 9000), ("CC-HQ", "6000", 22000),
        ("CC-HQ", "6500", 1500),
    ]
    with txn("demo-budgets"):
        for cc_code, acc_code, amount in plan:
            if cc_code not in cc:
                continue
            b = Budget(month=month, shop_id=cc[cc_code].id,
                       account_code=acc_code, amount=float(amount))
            db.add(b)
            db.flush()
            capture(db, b)
    stats["crm"] += 1
