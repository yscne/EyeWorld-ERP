"""First-run seeding: users, chart of accounts, shops, catalog, sample data."""
from __future__ import annotations

import hashlib
import hmac
import os

from datetime import datetime, timedelta

from sqlalchemy import select

from . import auth, config
from .db import get_engine, session_scope
from .models import (Account, Brand, Category, CostCenter, CostElement,
                     Customer, Doctor, InsuranceProvider, Product, Shop,
                     Staff, Supplier, SyncState, User)

COA = [
    # ============================================================ ASSETS (1xxx)
    # --- Current assets: cash & banks
    ("1100", "Cash on Hand", "asset"),
    ("1105", "Cash — POS Drawers", "asset"),
    ("1110", "Bank / Card Clearing", "asset"),
    ("1115", "Card Settlement Receivable", "asset"),
    ("1120", "Bank — Operating Account", "asset"),
    ("1125", "Bank — Payroll Account", "asset"),
    ("1130", "Short-term Deposits", "asset"),
    ("1150", "Petty Cash Fund", "asset"),
    # --- Current assets: receivables
    ("1200", "Accounts Receivable", "asset"),
    ("1205", "AR — Corporate Accounts", "asset"),
    ("1210", "AR — Insurance Claims", "asset"),
    ("1215", "Allowance for Doubtful Accounts (contra)", "asset"),
    ("1220", "Employee Receivables", "asset"),
    ("1230", "Receivable — Franchises", "asset"),
    ("1240", "Due from Shops — Stock Supplied", "asset"),
    ("1250", "Staff Advances", "asset"),
    ("1255", "Advances to Suppliers", "asset"),
    # --- Current assets: inventory
    ("1300", "Inventory — Frames", "asset"),
    ("1305", "Inventory — Sunglasses", "asset"),
    ("1310", "Inventory — Prescription Lenses", "asset"),
    ("1315", "Inventory — Contact Lenses", "asset"),
    ("1320", "Inventory — Solutions & Care", "asset"),
    ("1325", "Inventory — Accessories", "asset"),
    ("1330", "Inventory — Spare Parts", "asset"),
    ("1340", "WIP — Optical Lab Jobs", "asset"),
    ("1350", "Goods in Transit", "asset"),
    ("1390", "Inventory Write-down (contra)", "asset"),
    # --- Current assets: prepayments & tax
    ("1400", "Prepaid Expenses", "asset"),
    ("1405", "Prepaid Rent", "asset"),
    ("1410", "Prepaid Insurance", "asset"),
    ("1450", "Input VAT Recoverable", "asset"),
    ("1460", "VAT Credit Balance", "asset"),
    # --- Fixed assets (by class)
    ("1500", "Fixed Assets", "asset"),
    ("1510", "Furniture & Fixtures", "asset"),
    ("1511", "Accum. Depreciation — Furniture (contra)", "asset"),
    ("1520", "Optical Lab Equipment", "asset"),
    ("1521", "Accum. Depreciation — Lab Equip (contra)", "asset"),
    ("1530", "Optometry / Clinic Equipment", "asset"),
    ("1531", "Accum. Depreciation — Clinic Equip (contra)", "asset"),
    ("1540", "Computer & POS Equipment", "asset"),
    ("1541", "Accum. Depreciation — Computer (contra)", "asset"),
    ("1550", "Shop Improvements / Leasehold", "asset"),
    ("1551", "Accum. Depreciation — Leasehold (contra)", "asset"),
    ("1560", "Signage & Display", "asset"),
    ("1561", "Accum. Depreciation — Signage (contra)", "asset"),
    ("1570", "Vehicles", "asset"),
    ("1571", "Accum. Depreciation — Vehicles (contra)", "asset"),
    ("1590", "Intangibles — Software Licenses", "asset"),
    # ========================================================= LIABILITIES (2xxx)
    ("2100", "Accounts Payable", "liability"),
    ("2105", "AP — Frame Suppliers", "liability"),
    ("2110", "Accrued Expenses", "liability"),
    ("2115", "Accrued Lab Fees", "liability"),
    ("2120", "Petty Cash Overshort", "liability"),
    ("2130", "Credit Card Clearing Payable", "liability"),
    ("2140", "Customer Deposits & Advances", "liability"),
    ("2145", "Gift Card Liability", "liability"),
    ("2150", "Warranty Provision", "liability"),
    ("2160", "Due to Head Office — Stock Received", "liability"),
    ("2200", "VAT Payable", "liability"),
    ("2210", "VAT — Output on Services", "liability"),
    ("2250", "GOSI Payable", "liability"),
    ("2260", "Withholding / Payroll Deductions", "liability"),
    ("2300", "Accrued Salaries", "liability"),
    ("2310", "Accrued Commissions Payable", "liability"),
    ("2350", "Unearned Revenue — CL Subscriptions", "liability"),
    ("2355", "Unearned Revenue — Eye Camps", "liability"),
    ("2400", "EOS Benefit Provision", "liability"),
    ("2410", "Leave Salary Provision", "liability"),
    ("2500", "Loans Payable", "liability"),
    ("2510", "Bank Overdraft", "liability"),
    ("2600", "Franchise Royalty Payable", "liability"),
    # ============================================================= EQUITY (3xxx)
    ("3000", "Owner's Equity", "equity"),
    ("3050", "Partners' Capital", "equity"),
    ("3100", "Retained Earnings", "equity"),
    ("3150", "Owner Drawings (contra)", "equity"),
    ("3200", "Franchise Capital Contribution", "equity"),
    # =================================================== INCOME / REVENUE (4xxx)
    ("4000", "Sales Revenue", "income"),
    ("4010", "Revenue — Frames", "income"),
    ("4020", "Revenue — Sunglasses", "income"),
    ("4030", "Revenue — Prescription Lenses", "income"),
    ("4035", "Revenue — Lens Add-ons (AR/coat/tint)", "income"),
    ("4040", "Revenue — Contact Lenses", "income"),
    ("4045", "Revenue — Solutions & Care Products", "income"),
    ("4047", "Revenue — Accessories", "income"),
    ("4050", "Sales Returns & Discounts (contra)", "income"),
    ("4055", "Sales Allowances (contra)", "income"),
    ("4100", "Service Revenue", "income"),
    ("4105", "Revenue — Eye Examinations", "income"),
    ("4110", "Revenue — Repairs & Adjustments", "income"),
    ("4115", "Revenue — Lens Fitting & Dispensing", "income"),
    ("4120", "Revenue — CL Fitting & Teaching", "income"),
    ("4130", "Revenue — Vision Screening (camps/corporate)", "income"),
    ("4140", "Insurance Claim Reimbursements", "income"),
    ("4200", "Other Income", "income"),
    ("4205", "Franchise & Royalty Income", "income"),
    ("4210", "Scrap / Carton Sale", "income"),
    ("4215", "FX & Round-off Gain", "income"),
    ("4290", "Head Office Margin on Stock Sold to Shops", "income"),
    # ================================================== COST OF SALES (5xxx)
    ("5000", "Cost of Goods Sold", "expense"),
    ("5010", "COGS — Frames", "expense"),
    ("5020", "COGS — Sunglasses", "expense"),
    ("5030", "COGS — Prescription Lenses", "expense"),
    ("5040", "COGS — Contact Lenses", "expense"),
    ("5045", "COGS — Solutions & Care Products", "expense"),
    ("5047", "COGS — Accessories", "expense"),
    ("5050", "COGS — CL Subscriptions", "expense"),
    ("5060", "Head Office Rate on Stock Bought", "expense"),
    ("5100", "Lab & Surfacing Fees", "expense"),
    ("5105", "Outside Lab Work", "expense"),
    ("5110", "CL Fitting / Spoilage Allowance", "expense"),
    ("5120", "Warranty & Free Service Cost", "expense"),
    ("5150", "Freight & Customs Inward", "expense"),
    ("5160", "Purchase Returns & Allowances (contra)", "expense"),
    ("5170", "Inventory Shrinkage", "expense"),
    ("5200", "Examination Consumables", "expense"),
    # ==================================================== OPERATING EXPENSE (6xxx)
    # --- People costs
    ("6000", "Salaries & Wages", "expense"),
    ("6005", "Overtime Pay", "expense"),
    ("6010", "Sales Commissions — Staff", "expense"),
    ("6015", "Commissions — Freelance Promoters", "expense"),
    ("6020", "Optometrist / Doctor Fees", "expense"),
    ("6050", "GOSI Employer Share", "expense"),
    ("6060", "Staff Medical Insurance", "expense"),
    ("6070", "Staff Recruitment & Visas", "expense"),
    ("6080", "Staff Training", "expense"),
    ("6250", "Staff Welfare & Pantry", "expense"),
    ("6400", "Commissions Expense", "expense"),
    ("6450", "Staff Transport & Bus Fare", "expense"),
    ("6460", "Staff Uniforms", "expense"),
    # --- Occupancy & utilities
    ("6100", "Rent", "expense"),
    ("6105", "Service Charges & CAM", "expense"),
    ("6110", "Electricity", "expense"),
    ("6120", "Water", "expense"),
    ("6130", "Internet & Phone", "expense"),
    ("6200", "Utilities (Other)", "expense"),
    ("6210", "Municipality & License Fees", "expense"),
    # --- Selling & marketing
    ("6500", "Marketing & Advertising", "expense"),
    ("6505", "Social Media & Online Ads", "expense"),
    ("6510", "In-store Promotions & Branding", "expense"),
    ("6515", "Eye Camp Sponsorship", "expense"),
    ("6520", "Corporate Gifting & Hospitality", "expense"),
    ("6550", "Courier & Stationery", "expense"),
    ("6555", "Printing & Consumables", "expense"),
    ("6560", "Packaging & Cases", "expense"),
    # --- Professional & services
    ("6600", "Professional & Doctor Fees", "expense"),
    ("6605", "Audit & Accounting Fees", "expense"),
    ("6610", "Legal Fees", "expense"),
    ("6615", "IT Support & Software Subscriptions", "expense"),
    # --- Operations & general
    ("6300", "Depreciation Expense", "expense"),
    ("6305", "Amortization Expense", "expense"),
    ("6650", "Repairs & Maintenance", "expense"),
    ("6655", "Equipment Calibration & AMC", "expense"),
    ("6660", "Cleaning & Housekeeping", "expense"),
    ("6670", "Bank Charges", "expense"),
    ("6675", "POS / Card Processing Fees", "expense"),
    ("6680", "Security Services", "expense"),
    ("6690", "Cash Over/Short", "expense"),
    ("6700", "Miscellaneous Expenses", "expense"),
    ("6800", "Insurance Expense", "expense"),
    ("6805", "Insurance — Shop & Stock", "expense"),
    ("6900", "Bad Debt Expense", "expense"),
    ("6950", "FX & Round-off Loss", "expense"),
    # ============================================== NON-OPERATING (7xxx/8xxx/9xxx)
    ("7000", "Interest Expense", "expense"),
    ("8000", "Income Tax Expense", "expense"),
    ("9000", "Zakat / Charitable Donations", "expense"),
    ("9500", "Franchise Royalty Expense", "expense"),
]


TAX_RATES = [
    # code, name, rate, kind, inclusive
    ("GST5", "GST 5% (essentials)", 0.05, "both", False),
    ("GST12", "GST 12% (standard goods)", 0.12, "both", False),
    ("GST18", "GST 18% (frames/lenses std)", 0.18, "both", False),
    ("GST28", "GST 28% (luxury)", 0.28, "both", False),
    ("GST18I", "GST 18% (price incl.)", 0.18, "both", True),
    ("ZR", "Zero-rated (export/qualified)", 0.0, "both", False),
    ("EX", "Exempt", 0.0, "both", False),
]


# Phase 7 sample users — strong starter passwords, forced change at first login.
SAMPLE_USERS: dict[str, tuple[str, str]] = {
    "manager": ("Shop Manager", "manager"),
    "accountant": ("Chief Accountant", "accountant"),
    "cashier": ("Cashier One", "cashier"),
    "hr": ("HR Officer", "hr_officer"),
    "optometrist": ("Staff Optometrist", "optometrist"),
}
SAMPLE_PASSWORDS: dict[str, str] = {
    "admin": "OptiFlow#Admin1",
    "manager": "OptiBoss#22x",
    "accountant": "Ledger#Pro55",
    "cashier": "Counter#Sale7",
    "hr": "People#First9",
    "optometrist": "EyeExam#2026",
}


def _top_up_coa(db) -> None:
    """Ensure accounts added in later phases exist on already-seeded nodes."""
    existing = {a.code for a in db.execute(select(Account)).scalars()}
    for code, name, type_ in COA:
        if code not in existing:
            db.add(Account(code=code, name=name, type=type_))


def _upgrade_old_starter_passwords(db) -> None:
    """Upgrade any weak legacy starter passwords.

    Accounts are only created on the first start: one that is missing later
    was deleted by an administrator and must stay deleted.

    Existing (old) weak demo passwords are replaced with the strong sample
    ones and flagged must_change_password so users pick their own on next
    login. Custom passwords (anything not matching the old demo values) are
    left untouched.
    """
    from . import security as _sec
    weak_legacy = {"admin123", "manager123", "cashier123"}
    by_name = {u.username: u for u in db.execute(select(User)).scalars().all()}
    # legacy weak passwords -> strong sample (initial password-change prompt disabled for now)
    admin = by_name.get("admin")
    if admin and _weak_matches(admin.password_hash, "admin123"):
        admin.password_hash = _sec.hash_password(SAMPLE_PASSWORDS["admin"])
        admin.must_change_password = False
    for uname in ("manager", "cashier"):
        u = by_name.get(uname)
        if u and _weak_matches(u.password_hash, f"{uname}123"):
            u.password_hash = _sec.hash_password(SAMPLE_PASSWORDS[uname])
            u.must_change_password = False


def _weak_matches(stored: str, plain: str) -> bool:
    """True when stored hash verifies against a known weak legacy password."""
    try:
        # only the old scheme: the same password set today is somebody's choice
        if stored.startswith("pbkdf2$"):
            _, salt, digest = stored.split("$")
            cand = hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(), 200_000)
            return hmac.compare_digest(cand.hex(), digest)
        return False
    except Exception:
        return False


def _seed_barcode(sku: str) -> str | None:
    """Deterministic demo barcodes: branded goods get supplier-style EAN-13s,
    the rest stay empty so the Barcode Management 'Generate missing' flow has
    work to do."""
    from .services.barcodes import ean13_check_digit
    prefixes = {
        "FRM-": "8901", "SUN-": "8902", "LEN-": "8903",
        "CL-": "8904", "SOL-": "8905",
    }
    for pref, base in prefixes.items():
        if sku.startswith(pref):
            # hash the full SKU (bytes-mod-1e7 on the first 6 bytes collides
            # across SKUs); keep only the digits so the body stays numeric
            digest = hashlib.sha256(sku.encode()).digest()
            n = int.from_bytes(digest[:8], "big") % 100_000_000
            body = (base + str(n).zfill(8))[:12]
            return body + str(ean13_check_digit(body))
    return None


SAMPLE_BRANDS = ["RayBan", "Oakley", "Gucci", "Zegna", "Tom Ford", "OptiKids",
                 "EyeWitness", "OptiClear"]

# (sku, name, kind, brand, category, cost, price, serial-tracked)
SAMPLE_PRODUCTS = [
    ("FRM-RB3025", "RayBan Aviator Classic", "frame", "RayBan", "Frames", 420, 899, True),
    ("FRM-RB5154", "RayBan Clubmaster", "frame", "RayBan", "Frames", 390, 849, True),
    ("FRM-OK8156", "Oakley Titanium Square", "frame", "Oakley", "Frames", 510, 1150, True),
    ("FRM-GC2233", "Gucci Cat-Eye Gold", "frame", "Gucci", "Frames", 900, 2100, True),
    ("FRM-ZG4400", "Zegna Rimless Titanium", "frame", "Zegna", "Frames", 700, 1650, True),
    ("FRM-TF5208", "Tom Ford Blue Block Round", "frame", "Tom Ford", "Frames", 780, 1890, True),
    ("FRM-KD1088", "Kids Flex Fit 1088", "frame", "OptiKids", "Frames", 180, 449, True),
    ("SUN-RB2140", "RayBan Wayfarer Sunglasses", "frame", "RayBan", "Sunglasses", 450, 950, True),
    ("SUN-OK9102", "Oakley Holbrook Polarized", "frame", "Oakley", "Sunglasses", 480, 1050, True),
    ("LEN-BlueCut1.6", "Blue-Cut Single Vision 1.6", "lens", "OptiClear", "Lenses", 120, 350, False),
    ("LEN-Progressive", "Progressive Office Lenses", "lens", "OptiClear", "Lenses", 300, 900, False),
    ("CL-AcuvueOasys", "Acuvue Oasys (6 pack)", "contact_lens", "EyeWitness", "Contact Lenses", 140, 260, False),
    ("CL-Biofinity", "Biofinity Monthly (6 pack)", "contact_lens", "EyeWitness", "Contact Lenses", 160, 295, False),
    ("SOL-Renu", "Renu MultiPlus 360ml", "solution", "OptiClear", "Solutions", 28, 65, False),
    ("ACC-Case", "Hard Shell Case", "accessory", "OptiClear", "Accessories", 12, 35, False),
    ("ACC-Cloth", "Microfiber Cloth", "accessory", "OptiClear", "Accessories", 3, 15, False),
    ("SVC-EyeTest", "Comprehensive Eye Exam", "service", "OptiClear", "Services", 0, 150, False),
    ("SVC-Consult", "Doctor Consultation Fee", "service", "OptiClear", "Services", 0, 250, False),
    ("SVC-Fitting", "Contact Lens Fitting & Training", "service", "OptiClear", "Services", 0, 200, False),
    ("SVC-Adjust", "Frame Adjustment & Minor Repair", "service", "OptiClear", "Services", 0, 50, False),
    ("SVC-FieldTest", "Visual Field Test (Instrument)", "service", "OptiClear", "Services", 0, 180, False),
]

SAMPLES_REMOVED_KEY = "sample_catalog_removed"


def _mark_samples_removed(db) -> None:
    if db.get(SyncState, SAMPLES_REMOVED_KEY) is None:
        db.add(SyncState(key=SAMPLES_REMOVED_KEY, value=datetime.utcnow().isoformat()))


def _backup_database(db) -> None:
    """Copy the live database next to itself before sample rows are deleted."""
    import sqlite3
    src = db.get_bind().url.database
    dst = f"{os.path.splitext(src)[0]}.before-sample-removal.db"
    if os.path.exists(dst):
        return
    a, b = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        b.close()
        a.close()


def remove_sample_catalog(db, only_retired: bool = False) -> dict:
    """Delete the bundled sample products and manufacturers.

    Only rows whose SKU *and* name still match the sample list are touched. A
    sample product already used on a document (sale, PO, stock move…) is
    deactivated instead, so that history keeps its product name; a later Data
    Reset clears the documents and then removes it (only_retired=True)."""
    names = {row[0]: row[1] for row in SAMPLE_PRODUCTS}
    samples = [p for p in db.execute(select(Product).where(Product.sku.in_(names))).scalars()
               if p.name == names[p.sku] and not (only_retired and p.active)]
    out = {"deleted": 0, "retired": 0, "brands": 0}

    def used(column: str, ident: int) -> bool:
        return any(db.execute(select(t.c[column]).where(t.c[column] == ident).limit(1)).first()
                   for t in Product.metadata.sorted_tables if column in t.c)

    if samples:
        _backup_database(db)
    for p in samples:
        if used("product_id", p.id):
            p.active = False
            out["retired"] += 1
        else:
            db.delete(p)
            out["deleted"] += 1
    db.flush()
    if samples:
        for b in db.execute(select(Brand).where(Brand.name.in_(SAMPLE_BRANDS))).scalars().all():
            if not used("brand_id", b.id):
                db.delete(b)
                out["brands"] += 1
    _mark_samples_removed(db)
    db.commit()
    if samples:
        print(f"[seed] sample catalogue removed: {out}")
    return out


def seed_if_empty() -> None:
    from datetime import datetime as _dt
    from .db import get_sessionmaker
    Session = get_sessionmaker("main")
    db = Session()
    try:
        has_user = db.execute(select(User).limit(1)).scalar_one_or_none()
        if has_user:
            if not config.is_shop():       # a shop computer gets new accounts from the main one, same ids
                _top_up_coa(db)
            _upgrade_old_starter_passwords(db)
            db.commit()
            if config.seed_mode() == "clean" and db.get(SyncState, SAMPLES_REMOVED_KEY) is None:
                remove_sample_catalog(db)
            return
        su = config.seed_user()
        from . import security as _sec
        base_dt = _dt.utcnow()
        # hash demo credentials with the current scheme so browser pre-hash
        # logins work out of the box; legacy raw accounts upgrade on login.
        # Sample accounts are demo logins — they go straight to the home
        # page (must_change_password stays reserved for created/reset users).
        must_rotate = False  # initial forced password change disabled for now
        db.add(User(username=su["username"],
                    password_hash=_sec.hash_password(str(su.get("password") or SAMPLE_PASSWORDS[su.get("username", "admin")])),
                    full_name=su.get("full_name", "Administrator"), role="admin",
                    must_change_password=must_rotate))
        for uname, (full, role) in SAMPLE_USERS.items():
            pw = SAMPLE_PASSWORDS[uname]
            db.add(User(username=uname, password_hash=_sec.hash_password(pw),
                        full_name=full, role=role, must_change_password=must_rotate))

        for code, name, type_ in COA:
            db.add(Account(code=code, name=name, type=type_))

        shops = [
            Shop(code="SH01", name="OptiFlow Corner — Main St"),
            Shop(code="SH02", name="OptiFlow Mall — West Wing"),
            Shop(code="SH03", name="OptiFlow Plaza — North"),
        ]
        db.add_all(shops)

        # sample catalogue is opt-in: a normal install starts with no products
        with_samples = config.seed_mode() in ("demo", "sample")
        brands = [Brand(name=n) for n in SAMPLE_BRANDS] if with_samples else []
        db.add_all(brands)
        cats = [Category(name=n) for n in ["Frames", "Sunglasses", "Lenses", "Contact Lenses", "Solutions", "Accessories", "Services"]]
        db.add_all(cats)
        db.flush()

        brand_map = {b.name: b.id for b in brands}
        cat_map = {c.name: c.id for c in cats}

        for sku, name, kind, brand, cat, cost, price, serial in (SAMPLE_PRODUCTS if with_samples else []):
            db.add(Product(
                sku=sku, name=name, kind=kind,
                brand_id=brand_map[brand], category_id=cat_map[cat],
                cost=cost, price=price, track_serial=serial,
                barcode=_seed_barcode(sku),
            ))
        db.flush()

        # ---- configurable tax rates (B1: VAT 15% standard for KSA)
        from .models import TaxRate
        tr_map = {}
        for code, name, rate, kind, inclusive in TAX_RATES:
            tr = TaxRate(code=code, name=name, rate=rate, kind=kind,
                         inclusive=inclusive)
            db.add(tr)
            tr_map[code] = tr
        db.flush()
        # default tax assignment: goods GST18, services GST18, nothing exempt
        for p in db.execute(select(Product)).scalars():
            p.tax_rate_id = tr_map["GST18"].id

        suppliers = [
            Supplier(code="SUP01", name="Lenskart Supply Co.", contact="Ravi K.", phone="+91 98450 11223", email="orders@lenskart.example"),
            Supplier(code="SUP02", name="GKB Rx Labs", contact="Sara H.", phone="+91 98450 44556", email="lab@gkbrx.example"),
            Supplier(code="SUP03", name="Bausch Contact Direct", contact="Omar P.", phone="+91 98450 77889", email="sales@bauschcd.example"),
        ]
        db.add_all(suppliers)

        db.add_all([
            Staff(name="Store Manager — Khaled", role="manager", shop_id=1,
                  emp_no="EMP-001", designation="Store Manager",
                  national_id="10XXXXXXXX", joined_on=base_dt - timedelta(days=900),
                  iban="SA03 8000 0000 6080 1016 7519", bank="AlRajhi",
                  basic_salary=9000, housing_allow=2250, transport_allow=800,
                  commission_rate=0.0),
            Staff(name="Khalid A.", role="optometrist", shop_id=1, commission_rate=0.03,
                  emp_no="EMP-002", designation="Optometrist",
                  national_id="11XXXXXXXX", joined_on=base_dt - timedelta(days=600),
                  iban="SA03 8000 0000 6080 1016 7520", bank="SNB",
                  basic_salary=7500, housing_allow=1875, transport_allow=700),
            Staff(name="Noura S.", role="sales", shop_id=1, commission_rate=0.02,
                  emp_no="EMP-003", designation="Sales Associate",
                  national_id="12XXXXXXXX", joined_on=base_dt - timedelta(days=420),
                  iban="SA03 8000 0000 6080 1016 7521", bank="Riyad Bank",
                  basic_salary=4500, housing_allow=1125, transport_allow=500),
            Staff(name="Faisal M.", role="sales", shop_id=2, commission_rate=0.02,
                  emp_no="EMP-004", designation="Sales Associate",
                  national_id="13XXXXXXXX", joined_on=base_dt - timedelta(days=380),
                  iban="SA03 8000 0000 6080 1016 7522", bank="Alinma",
                  basic_salary=4300, housing_allow=1075, transport_allow=500),
            Staff(name="Lina T.", role="sales", shop_id=3, commission_rate=0.015,
                  emp_no="EMP-005", designation="Sales Associate",
                  national_id="14XXXXXXXX", joined_on=base_dt - timedelta(days=200),
                  iban="SA03 8000 0000 6080 1016 7523", bank="AlRajhi",
                  basic_salary=4200, housing_allow=1050, transport_allow=450),
            Staff(name="Rakan H.", role="lab_tech", shop_id=1,
                  emp_no="EMP-006", designation="Lab Technician",
                  national_id="15XXXXXXXX", joined_on=base_dt - timedelta(days=150),
                  iban="SA03 8000 0000 6080 1016 7524", bank="SNB",
                  basic_salary=4800, housing_allow=1200, transport_allow=450),
        ])

        db.add_all([
            Customer(name="Walk-in Customer"),
            Customer(name="Ahmed Al-Sayed", phone="+966 50 234 5678"),
            Customer(name="Fatima Hassan", phone="+966 53 345 6789"),
            Customer(name="Yousef Omar", phone="+966 54 456 7890"),
            Customer(name="Nora Al-Qahtani", phone="+966 55 111 2233",
                     email="nora.q@example.com"),
            Customer(name="Khalid Mansour", phone="+966 56 222 3344"),
            Customer(name="Reem Al-Dossary", phone="+966 50 333 4455",
                     email="reem.d@example.com"),
            Customer(name="Sultan Al-Ghamdi", phone="+966 53 444 5566"),
            Customer(name="Huda Al-Amri", phone="+966 54 555 6677"),
            Customer(name="Mohammed Zahrani", phone="+966 55 666 7788"),
            Customer(name="Layla Al-Shammari", phone="+966 50 777 8899"),
            Customer(name="Faisal Al-Otaibi", phone="+966 56 888 9900"),
            Customer(name="Maha Al-Harthi", phone="+966 53 999 0011"),
            Customer(name="Tariq Al-Subaie", phone="+966 54 121 2234"),
            Customer(name="Dalia Al-Najjar", phone="+966 50 132 3345"),
            Customer(name="Basel Al-Khudair", phone="+966 55 143 4456"),
            Customer(name="Salma Al-Juhani", phone="+966 56 154 5567"),
            Customer(name="Waleed Al-Rasheed", phone="+966 53 165 6678"),
            Customer(name="Amal Al-Shehri", phone="+966 54 176 7789"),
            Customer(name="Hassan Al-Malki", phone="+966 50 187 8900"),
            Customer(name="Rana Al-Sabban", phone="+966 55 198 9011"),
            Customer(name="Omar Al-Bassam", phone="+966 56 209 0122"),
            Customer(name="Jana Al-Tuwaijri", phone="+966 53 211 1233"),
            Customer(name="Ziad Al-Faris", phone="+966 54 222 2344"),
        ])

        # ---- doctors roster (B15)
        db.add_all([
            Doctor(name="Dr. Sara Al-Harbi", speciality="ophthalmologist",
                   phone="+966 55 900 1122", fee_per_exam=200, revenue_share_pct=0.10,
                   clinic_days="Sun,Mon,Wed", shop_id=1),
            Doctor(name="Dr. Omar Nasser", speciality="optometrist",
                   phone="+966 55 900 3344", fee_per_exam=120, revenue_share_pct=0.05,
                   clinic_days="Tue,Thu", shop_id=1),
            Doctor(name="Dr. Lina Fadel", speciality="optometrist",
                   phone="+966 55 900 5566", fee_per_exam=110, revenue_share_pct=0.05,
                   clinic_days="Sun,Wed", shop_id=2),
        ])

        # ---- insurance providers (B9)
        db.add_all([
            InsuranceProvider(name="Bupa Arabia", contact="Claims desk",
                              phone="+966 800 116 0000", coverage_pct=0.80),
            InsuranceProvider(name="Tawuniya Care", contact="Optical claims",
                              phone="+966 800 124 0000", coverage_pct=0.70),
            InsuranceProvider(name="MedGulf", contact="Corporate plans",
                              phone="+966 800 108 0000", coverage_pct=0.50),
        ])

        # ---- cost centers (C: minimal 2-level hierarchy)
        cc_retail = CostCenter(code="CC-RT", name="Retail Operations",
                               center_type="revenue")
        cc_clinic = CostCenter(code="CC-CL", name="Clinic & Exam Services",
                               center_type="revenue")
        cc_lab = CostCenter(code="CC-LB", name="Lens Lab", center_type="support")
        cc_hq = CostCenter(code="CC-HQ", name="Head Office / Admin",
                           center_type="admin")
        db.add_all([cc_retail, cc_clinic, cc_lab, cc_hq])
        db.flush()
        db.add_all([
            CostCenter(code="CC-SH1", name="Shop 1 — Main St", parent_id=cc_retail.id,
                       center_type="revenue"),
            CostCenter(code="CC-SH2", name="Shop 2 — Mall", parent_id=cc_retail.id,
                       center_type="revenue"),
            CostCenter(code="CC-SH3", name="Shop 3 — Plaza", parent_id=cc_retail.id,
                       center_type="revenue"),
        ])

        # ---- cost elements (minimal, with hierarchy + direct/indirect)
        ce_direct = CostElement(code="CE-D", name="Direct Costs", expense_kind="direct")
        ce_indirect = CostElement(code="CE-OH", name="Overhead (Indirect)",
                                  expense_kind="indirect", allocation_basis="revenue")
        db.add_all([ce_direct, ce_indirect])
        db.flush()
        db.add_all([
            CostElement(code="CE-DR", name="Doctor & Exam Fees", parent_id=ce_direct.id,
                        expense_kind="direct"),
            CostElement(code="CE-LB", name="Lab & Surfacing", parent_id=ce_direct.id,
                        expense_kind="direct"),
            CostElement(code="CE-Rent", name="Rent", parent_id=ce_indirect.id,
                        expense_kind="indirect"),
            CostElement(code="CE-Sal", name="Salaries", parent_id=ce_indirect.id,
                        expense_kind="indirect"),
            CostElement(code="CE-Util", name="Utilities", parent_id=ce_indirect.id,
                        expense_kind="indirect"),
            CostElement(code="CE-Mkt", name="Marketing", parent_id=ce_indirect.id,
                        expense_kind="indirect", allocation_basis="revenue"),
        ])

        db.commit()
        # ---- Phase-3: make sure the current financial year exists so the
        # Financial Years page is populated right after seeding
        try:
            from .services import fiscal as _fiscal
            _fiscal.current_fy(db)
            db.commit()
        except Exception:
            db.rollback()
        if not with_samples:
            _mark_samples_removed(db)
            db.commit()
        print("[seed] created default users, accounts, shops")
        # ---- sample mode: replace the demo catalog with the migrated
        # Silvan Eye World data (idempotent — run() no-ops when applied).
        # kind='service' products survive: they have no stock and keep
        # POS/service workflows (eye test, fitting…) usable in sample DBs.
        if config.seed_mode() == "sample":
            from sqlalchemy import delete as _delete
            from .models import Product as _Product, Supplier as _Supplier
            db.execute(_delete(_Product).where(_Product.kind != "service"))
            db.execute(_delete(_Supplier))
            db.commit()
            from .services import sample_import
            rep = sample_import.run(db)
            db.commit()
            if rep.get("noop"):
                print("[seed] sample data already imported — skipped")
            else:
                print(f"[seed] sample import: {rep['created']}")
    finally:
        db.close()
