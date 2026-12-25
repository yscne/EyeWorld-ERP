"""OptiFlow domain models (SQLAlchemy 2.0 typed).

Design notes:
  - All document rows carry uuid (globally unique, sync-safe), branch_id and
    sequence numbers assigned by the sync capture layer.
  - Global reference data (catalog, suppliers, accounts, users) is owned by
    HQ and replicated out; transactional documents are owned by their branch.
  - Prices and money are stored as REAL for prototype simplicity; a production
    build would use integer minor units or Decimal.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def uid() -> str:
    return uuid.uuid4().hex


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------- users
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    full_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(30), default="cashier")  # admin|manager|cashier|accountant
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = all shops
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# --------------------------------------------------------------------- shops
class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)   # SH01
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    token: Mapped[str] = mapped_column(String(80), default=uid)  # sync credential
    state: Mapped[str] = mapped_column(String(40), default="Kerala")   # GST place of supply
    gstin: Mapped[str] = mapped_column(String(20), default="")
    is_franchise: Mapped[bool] = mapped_column(Boolean, default=False)    # else a branch
    # head office sells the shop its stock at cost + this % (services/shop_supply.py)
    supply_rate: Mapped[float] = mapped_column(Float, default=0.0)
    is_head_office: Mapped[bool] = mapped_column(Boolean, default=False)  # supplies the shops
    order_prefix: Mapped[str] = mapped_column(String(6), default="")  # sales orders: MAL-00001; from the name
    own_computer: Mapped[bool] = mapped_column(Boolean, default=False)  # works on its own shop computer
    # the 2 digits every barcode of this shop starts with (01, 02...; head office 00)
    barcode_no: Mapped[str] = mapped_column(String(2), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------------------- catalog
class Brand(Base):
    __tablename__ = "brands"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # set on the Tax & HSN page; products in the category follow these
    kind: Mapped[str] = mapped_column(String(20), default="")          # the Product.kind its items are
    hsn_code: Mapped[str] = mapped_column(String(12), default="")
    tax_rate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_power: Mapped[bool] = mapped_column(Boolean, default=False)    # order lines ask for eye, SPH, CYL, axis…
    sort: Mapped[int] = mapped_column(Integer, default=100)


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    sku: Mapped[str] = mapped_column(String(40), unique=True)
    # the maker's barcode printed on the box (EAN-13...), a second code to scan
    barcode: Mapped[str] = mapped_column(String(40), default="", index=True)
    # the barcode: 7 digits from 1000000, never changed, the same in every
    # shop (services/barcodes.py)
    item_no: Mapped[str] = mapped_column(String(7), default="")
    # one barcode per item per purchase order: the item this product is a
    # later purchase of, and the PO that brought it in
    lot_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    lot_po_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20), default="frame")  # frame|lens|accessory|contact_lens|solution|service
    brand_id: Mapped[int | None] = mapped_column(ForeignKey("brands.id"), nullable=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    cost: Mapped[float] = mapped_column(Float, default=0.0)        # current avg cost
    price: Mapped[float] = mapped_column(Float, default=0.0)       # retail price
    tax_rate: Mapped[float] = mapped_column(Float, default=0.15)   # fraction 0.15 = 15%
    tax_rate_id: Mapped[int | None] = mapped_column(ForeignKey("tax_rates.id"), nullable=True)
    unit: Mapped[str] = mapped_column(String(16), default="pcs")
    model: Mapped[str] = mapped_column(String(60), default="")   # frame model code
    colour: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[str] = mapped_column(String(20), default="")    # 51-18-140 etc.
    track_serial: Mapped[bool] = mapped_column(Boolean, default=False)
    hsn_code: Mapped[str] = mapped_column(String(12), default="")  # HSN/SAC, blank = derive by kind
    replacement_months: Mapped[int] = mapped_column(Integer, default=0)  # contact lens schedule (0 = n/a)
    min_level: Mapped[float] = mapped_column(Float, default=2.0)   # reorder point per shop
    description: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    in_app: Mapped[bool] = mapped_column(Boolean, default=True)    # shown in the customer app
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    brand: Mapped["Brand"] = relationship(lazy="joined")
    category: Mapped["Category"] = relationship(lazy="joined")


class Serial(Base):
    """One physical item (frame with color/size, lens pack...)."""
    __tablename__ = "serials"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    serial: Mapped[str] = mapped_column(String(80), default="")    # physical SN if any
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20), default="in_stock")  # in_stock|sold|transferred|returned_to_supplier|damaged
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class StockMove(Base):
    """Append-only stock ledger. Per-shop quantities are derived from it."""
    __tablename__ = "stock_moves"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    qty: Mapped[float] = mapped_column(Float)                       # +in / -out
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(String(30))                 # grn|sale|refund|adjust|transfer_out|transfer_in|opening|dispose
    ref_type: Mapped[str] = mapped_column(String(30), default="")
    ref_id: Mapped[int] = mapped_column(Integer, default=0)
    ref_uuid: Mapped[str] = mapped_column(String(32), default="")
    moved_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    note: Mapped[str] = mapped_column(String(200), default="")


class Damage(Base):
    """Damage/loss register: stock out with shrinkage GL posting."""
    __tablename__ = "damages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(20), default="")
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(String(20), default="damaged")
    # damaged|broken|scratched|expired|lost|theft|other
    serial_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="recorded")
    # recorded|written_off|recovered
    reported_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ------------------------------------------------------------------ partners
class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    contact: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(200), default="")
    payment_terms: Mapped[str] = mapped_column(String(60), default="30 days")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), default="")
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)
    email: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    credit_limit: Mapped[float] = mapped_column(Float, default=0.0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    loyalty_points: Mapped[int] = mapped_column(Integer, default=0)
    loyalty_tier: Mapped[str] = mapped_column(String(20), default="silver")  # silver|gold|platinum
    place: Mapped[str] = mapped_column(String(80), default="")   # town / locality shown to staff
    state: Mapped[str] = mapped_column(String(40), default="Kerala")  # GST place of supply (CGST/SGST vs IGST)
    corporate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # CorporateAccount
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # where they were added
    source: Mapped[str] = mapped_column(String(20), default="walk_in")  # walk_in|referral|camp|online
    referred_by: Mapped[int | None] = mapped_column(Integer, nullable=True)  # referrer customer id
    birth_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    marketing_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    preferred_channel: Mapped[str] = mapped_column(String(20), default="phone")  # phone|sms|whatsapp|email
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Patient(Base):
    """A person on a customer account. One phone number (the account) can book
    for several people: the holder, children, parents. relation "self" is the
    account holder."""
    __tablename__ = "patients"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    mrd_no: Mapped[str] = mapped_column(String(30), default="", index=True)  # medical record number, MRD-000001
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(120))
    relation: Mapped[str] = mapped_column(String(20), default="self")  # self|spouse|child|parent|other
    birth_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    gender: Mapped[str] = mapped_column(String(10), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Prescription(Base):
    __tablename__ = "prescriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    number: Mapped[str] = mapped_column(String(30), default="", index=True)  # PRX-000001
    exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True)     # the eye test it came from
    patient_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # who on the account
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    optometrist: Mapped[str] = mapped_column(String(120), default="")
    right_sphere: Mapped[float | None] = mapped_column(Float, nullable=True)
    right_cylinder: Mapped[float | None] = mapped_column(Float, nullable=True)
    right_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)
    right_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    left_sphere: Mapped[float | None] = mapped_column(Float, nullable=True)
    left_cylinder: Mapped[float | None] = mapped_column(Float, nullable=True)
    left_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)
    left_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    pd: Mapped[float | None] = mapped_column(Float, nullable=True)  # pupillary distance
    issued_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # the doctor's part, written on the eye test (prescribed_at None = still waiting)
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diagnosis: Mapped[str] = mapped_column(String(300), default="")
    advice: Mapped[str] = mapped_column(Text, default="")
    prescribed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EyeExam(Base):
    """Clinical eye examination / vision vitals, one per exam visit.

    Refraction per eye (OD right, OS left) plus ocular health readings,
    systemic history and lifestyle factors. Recall date drives the
    recall-due report; expires_at powers contact-Rx expiry checks.
    """
    __tablename__ = "eye_exams"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    patient_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # who on the account
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # staff/doctor
    # optometrist who performed refraction (doctors table, speciality=optometrist)
    optometrist_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exam_date: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    recall_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    # ---- refraction (spectacle Rx)
    od_sphere: Mapped[float | None] = mapped_column(Float, nullable=True)
    od_cylinder: Mapped[float | None] = mapped_column(Float, nullable=True)
    od_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)
    od_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    od_prism: Mapped[str] = mapped_column(String(40), default="")   # e.g. "2 BO"
    od_va: Mapped[str] = mapped_column(String(20), default="")      # visual acuity e.g. 20/20
    os_sphere: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_cylinder: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)
    os_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_prism: Mapped[str] = mapped_column(String(40), default="")
    os_va: Mapped[str] = mapped_column(String(20), default="")
    pd_distance: Mapped[float | None] = mapped_column(Float, nullable=True)
    pd_near: Mapped[float | None] = mapped_column(Float, nullable=True)
    od_seg_height: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_seg_height: Mapped[float | None] = mapped_column(Float, nullable=True)
    # ---- ocular health vitals
    od_iop: Mapped[float | None] = mapped_column(Float, nullable=True)  # mmHg
    os_iop: Mapped[float | None] = mapped_column(Float, nullable=True)
    vision_type: Mapped[str] = mapped_column(String(30), default="normal")  # normal|blurred|double|light_sensitivity
    power_type: Mapped[str] = mapped_column(String(30), default="emmetropia")  # myopia|hypermetropia|presbyopia|astigmatism|emmetropia
    colour_vision: Mapped[str] = mapped_column(String(30), default="normal")  # normal|red_green|other
    binocular_notes: Mapped[str] = mapped_column(String(200), default="")
    anterior_seg: Mapped[str] = mapped_column(String(200), default="")  # slit-lamp findings
    fundus: Mapped[str] = mapped_column(String(200), default="")        # retina findings
    # ---- medical & lifestyle history
    hist_diabetes: Mapped[bool] = mapped_column(Boolean, default=False)
    hist_hypertension: Mapped[bool] = mapped_column(Boolean, default=False)
    hist_heart: Mapped[bool] = mapped_column(Boolean, default=False)
    hist_thyroid: Mapped[bool] = mapped_column(Boolean, default=False)
    hist_pregnant: Mapped[bool] = mapped_column(Boolean, default=False)
    family_eye_disease: Mapped[str] = mapped_column(String(120), default="")
    allergies: Mapped[str] = mapped_column(String(120), default="")
    medications: Mapped[str] = mapped_column(String(160), default="")
    occupation: Mapped[str] = mapped_column(String(80), default="")
    screen_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outdoor_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    drives_night: Mapped[bool] = mapped_column(Boolean, default=False)
    sports: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ContactLensRx(Base):
    """Contact-lens (fitting) prescription separate from the spectacle Rx."""
    __tablename__ = "contact_lens_rx"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    fitter: Mapped[str] = mapped_column(String(120), default="")
    exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    od_brand: Mapped[str] = mapped_column(String(80), default="")
    od_bc: Mapped[float | None] = mapped_column(Float, nullable=True)   # base curve
    od_dia: Mapped[float | None] = mapped_column(Float, nullable=True)  # diameter
    od_power: Mapped[float | None] = mapped_column(Float, nullable=True)
    od_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)  # toric
    os_brand: Mapped[str] = mapped_column(String(80), default="")
    os_bc: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_dia: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_power: Mapped[float | None] = mapped_column(Float, nullable=True)
    os_axis: Mapped[int | None] = mapped_column(Integer, nullable=True)
    od_add: Mapped[float | None] = mapped_column(Float, nullable=True)  # multifocal
    os_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    wear_schedule: Mapped[str] = mapped_column(String(30), default="daily")  # daily|2weekly|monthly
    issued_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    trial_given: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ServiceTicket(Base):
    """Repairs & adjustments workshop log (frame service history)."""
    __tablename__ = "service_tickets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # original purchase
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    ticket_type: Mapped[str] = mapped_column(String(30), default="adjustment")  # adjustment|repair|screw|nose_pad|other
    description: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|in_progress|ready|closed
    is_warranty: Mapped[bool] = mapped_column(Boolean, default=False)
    charge: Mapped[float] = mapped_column(Float, default=0.0)
    technician: Mapped[str] = mapped_column(String(80), default="")
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Warranty(Base):
    """Warranty registered against a sale (frame / lens / contact)."""
    __tablename__ = "warranties"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    sale_id: Mapped[int] = mapped_column(Integer, index=True)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(30), default="frame")  # frame|lens|contact_lens
    months: Mapped[int] = mapped_column(Integer, default=12)
    start_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|claimed|expired|void
    notes: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class InsuranceProvider(Base):
    __tablename__ = "insurance_providers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    contact: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    coverage_pct: Mapped[float] = mapped_column(Float, default=0.0)  # fraction 0..1
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class InsuranceClaim(Base):
    __tablename__ = "insurance_claims"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    provider_id: Mapped[int] = mapped_column(Integer, index=True)
    customer_id: Mapped[int] = mapped_column(Integer, default=0)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    billed: Mapped[float] = mapped_column(Float, default=0.0)     # claim value
    approved: Mapped[float] = mapped_column(Float, default=0.0)   # paid by insurer
    patient_share: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="submitted")  # submitted|approved|rejected|paid
    submitted_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    settled_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class LabJob(Base):
    """Surfacing/edging job sent to an in-store or external lab."""
    __tablename__ = "lab_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # sales order it was made for
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    prescription_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rx_summary: Mapped[str] = mapped_column(String(160), default="")  # snapshot e.g. "R:-2.00-0.50x175 L:-1.75..."
    lab_name: Mapped[str] = mapped_column(String(80), default="in-store")
    status: Mapped[str] = mapped_column(String(20), default="ordered")  # ordered|surfaced|edged|fitted|ready|delivered|cancelled
    remake_count: Mapped[int] = mapped_column(Integer, default=0)       # sent back by a failed check
    lab_shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # head office when made there
    promised_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Appointment(Base):
    """Eye-exam / clinic appointment booking."""
    __tablename__ = "appointments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    slot: Mapped[datetime] = mapped_column(DateTime, index=True)
    duration_min: Mapped[int] = mapped_column(Integer, default=30)
    purpose: Mapped[str] = mapped_column(String(30), default="exam")  # exam|fitting|consult|fieldtest|pickup
    status: Mapped[str] = mapped_column(String(20), default="booked")  # booked|completed|no_show|cancelled
    reminder_channel: Mapped[str] = mapped_column(String(20), default="sms")
    notes: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    app_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # booked in the customer app


class LoyaltyEntry(Base):
    """Points ledger: earn on sales, redeem at POS, adjust manually."""
    __tablename__ = "loyalty_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    points: Mapped[int] = mapped_column(Integer, default=0)   # +earn / -redeem
    reason: Mapped[str] = mapped_column(String(120), default="")
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Doctor(Base):
    """Visiting ophthalmologist / optometrist roster with fee model."""
    __tablename__ = "doctors"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    speciality: Mapped[str] = mapped_column(String(80), default="optometrist")  # optometrist|ophthalmologist
    phone: Mapped[str] = mapped_column(String(40), default="")
    fee_per_exam: Mapped[float] = mapped_column(Float, default=0.0)   # paid per exam done
    revenue_share_pct: Mapped[float] = mapped_column(Float, default=0.0)  # fraction of service revenue
    clinic_days: Mapped[str] = mapped_column(String(60), default="")  # e.g. "Sun,Mon,Wed"
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------------------ costing
class CostCenter(Base):
    """Cost center: shop, department or function. Self-nesting via parent_id."""
    __tablename__ = "cost_centers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # hierarchy
    center_type: Mapped[str] = mapped_column(String(30), default="revenue")  # revenue|support|admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CostElement(Base):
    """Cost element: groups expense accounts for costing analysis.

    expense_kind separates direct costs (traceable to a job/product:
    lens surfacing, doctor fee per exam) from indirect overhead
    (rent, utilities, admin salaries) that must be allocated.
    """
    __tablename__ = "cost_elements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expense_kind: Mapped[str] = mapped_column(String(20), default="indirect")  # direct|indirect
    allocation_basis: Mapped[str] = mapped_column(String(30), default="revenue")  # revenue|headcount|floorspace|manual
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class BudgetLine(Base):
    """Budget per cost center & expense account, monthly buckets."""
    __tablename__ = "budget_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    cost_center_id: Mapped[int] = mapped_column(Integer, index=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# -------------------------------------------------------------------- taxation
class TaxRate(Base):
    """Configurable tax: VAT, zero-rated, exempt, custom percentages."""
    __tablename__ = "tax_rates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)     # GST18, ZR, EX
    name: Mapped[str] = mapped_column(String(80))
    rate: Mapped[float] = mapped_column(Float, default=0.0)        # fraction 0.15
    kind: Mapped[str] = mapped_column(String(20), default="output")  # output|input|both
    inclusive: Mapped[bool] = mapped_column(Boolean, default=False)  # price includes tax
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# -------------------------------------------------------------------- expenses
class Expense(Base):
    """Operating expense voucher: rent, utilities, pantry, petty spend, etc."""
    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True, default=1)
    category: Mapped[str] = mapped_column(String(40), index=True)  # rent|utilities|petty|...
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    pay_method: Mapped[str] = mapped_column(String(20), default="cash")  # cash|card|bank|petty|credit
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0)   # input VAT portion
    vendor: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    spent_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    cost_center_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_element_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    petty_txn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PettyCashTxn(Base):
    """Imprest petty-cash fund movements: topup (in) and spend (out)."""
    __tablename__ = "petty_cash_txns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True, default=1)
    direction: Mapped[str] = mapped_column(String(10))             # in|out
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    category: Mapped[str] = mapped_column(String(40), default="")  # tea|food|bus|courier|topup
    note: Mapped[str] = mapped_column(String(200), default="")
    handled_by: Mapped[str] = mapped_column(String(80), default="")
    expense_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# -------------------------------------------------------------------- payroll
class PayrollRun(Base):
    """Monthly payroll batch per shop."""
    __tablename__ = "payroll_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    month: Mapped[str] = mapped_column(String(7), index=True)      # YYYY-MM
    shop_id: Mapped[int] = mapped_column(Integer, index=True, default=0)  # 0 = all
    gross_total: Mapped[float] = mapped_column(Float, default=0.0)
    deduction_total: Mapped[float] = mapped_column(Float, default=0.0)
    net_total: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|posted
    posted_je_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Payslip(Base):
    """One employee's pay for a payroll run."""
    __tablename__ = "payslips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    run_id: Mapped[int] = mapped_column(Integer, index=True)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True, default=1)
    basic: Mapped[float] = mapped_column(Float, default=0.0)
    housing: Mapped[float] = mapped_column(Float, default=0.0)
    transport: Mapped[float] = mapped_column(Float, default=0.0)
    other_allow: Mapped[float] = mapped_column(Float, default=0.0)
    deductions: Mapped[float] = mapped_column(Float, default=0.0)   # GOSI + advances
    gosi: Mapped[float] = mapped_column(Float, default=0.0)
    gross: Mapped[float] = mapped_column(Float, default=0.0)
    net: Mapped[float] = mapped_column(Float, default=0.0)

# ---------------------------------------------------------------------------
# Medical prescriptions (doctor-issued, with medicines & lab tests).
# The pharmacy/lab master data starts empty: every new item name used on a
# prescription line is auto-added to the master list (kind=medicine|test),
# so master data grows organically from real prescriptions.
class Medicine(Base):
    """Clinic item master — a medicine or a lab/diagnostic test."""
    __tablename__ = "medicines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(160), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="medicine")  # medicine|test
    form: Mapped[str] = mapped_column(String(40), default="")   # tablet, drop, capsule...
    strength: Mapped[str] = mapped_column(String(40), default="")  # e.g. 0.5%, 500mg
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MedicalPrescription(Base):
    """Doctor-issued medical prescription for a customer (optionally from an exam)."""
    __tablename__ = "medical_prescriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    diagnosis: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    issued_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MedicalPrescriptionLine(Base):
    """One medicine (with dosage) or one lab/diagnostic test per line."""
    __tablename__ = "medical_prescription_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    prescription_id: Mapped[int] = mapped_column(Integer, index=True)
    medicine_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    item_name: Mapped[str] = mapped_column(String(160), default="")  # snapshot
    kind: Mapped[str] = mapped_column(String(20), default="medicine")  # medicine|test
    dosage: Mapped[str] = mapped_column(String(60), default="")     # e.g. 1 drop
    frequency: Mapped[str] = mapped_column(String(60), default="")  # e.g. 2x daily
    duration_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    instructions: Mapped[str] = mapped_column(String(200), default="")
    seq: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# --------------------------------------------------------------- purchasing
class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    supplier_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|submitted|partial|received|closed|cancelled
    order_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    expected_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    total: Mapped[float] = mapped_column(Float, default=0.0)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    # a draft PO raised from a sales order's back orders (supplier_id 0 until
    # head office picks one); tracking/sent_at are shared with the shop
    sales_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tracking_no: Mapped[str] = mapped_column(String(80), default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ref_no: Mapped[str] = mapped_column(String(30), default="")  # given to the shop to check the status


class POLine(Base):
    __tablename__ = "po_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    po_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    received_qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    details: Mapped[str] = mapped_column(Text, default="")
    # back-to-back procurement: sales_order_line this purchase fulfils
    source_so_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    request_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # shop request it buys for


class LensCode(Base):
    """The barcode of one custom lens bought for a customer's order: the
    customer's shop number + a per-shop counter (0200017). Made when the
    order is saved, with the shop request line asking for it, so buying the
    request on any PO keeps the code; a remake gets a new code and the old one
    is marked replaced."""
    __tablename__ = "lens_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(8), unique=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)        # the customer's shop
    seq: Mapped[int] = mapped_column(Integer, default=0)             # the 5 digits after the shop number
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    so_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    request_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    po_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    product_id: Mapped[int] = mapped_column(Integer, default=0)
    unit: Mapped[int] = mapped_column(Integer, default=1)            # 1, 2... when a line is for more than one lens
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)  # active|replaced|cancelled
    replaced_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SOPurchaseLink(Base):
    """Back-to-back procurement trace: one sales order can trigger several
    purchase orders (one per supplier)."""
    __tablename__ = "so_purchase_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    sales_order_id: Mapped[int] = mapped_column(Integer, index=True)
    po_id: Mapped[int] = mapped_column(Integer, index=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class GRN(Base):
    """Goods received note — receives PO lines into stock."""
    __tablename__ = "grns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    po_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supplier_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    received_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    landed_cost: Mapped[float] = mapped_column(Float, default=0.0)
    vat_amount: Mapped[float] = mapped_column(Float, default=0.0)   # input VAT claimed
    purchaser_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # staff who sourced the buy
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class GRNLine(Base):
    __tablename__ = "grn_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    grn_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)


class PurchaseInvoice(Base):
    """Supplier purchase invoice — the financial document matching PO + GRN.

    Stock and input VAT are booked at GRN; the invoice reconciles the
    supplier's bill against the receipt and carries the payable.
    """
    __tablename__ = "purchase_invoices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    supplier_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    po_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    purchase_mode: Mapped[str] = mapped_column(String(12), default="credit")  # cash|credit
    supplier_inv_no: Mapped[str] = mapped_column(String(60), default="")
    supplier_inv_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    goods_total: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax_amount: Mapped[float] = mapped_column(Float, default=0.0)
    charges: Mapped[float] = mapped_column(Float, default=0.0)      # freight etc.
    total: Mapped[float] = mapped_column(Float, default=0.0)
    grn_total: Mapped[float] = mapped_column(Float, default=0.0)    # booked at GRN, for variance
    amount_paid: Mapped[float] = mapped_column(Float, default=0.0)
    match_status: Mapped[str] = mapped_column(String(16), default="new")  # matched|qty_var|price_var|no_ref
    status: Mapped[str] = mapped_column(String(16), default="posted")     # posted|part_paid|paid|cancelled
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PurchaseInvoiceLine(Base):
    __tablename__ = "purchase_invoice_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    invoice_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    particulars: Mapped[str] = mapped_column(String(200), default="")
    brand: Mapped[str] = mapped_column(String(60), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    colour: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[str] = mapped_column(String(20), default="")
    barcode: Mapped[str] = mapped_column(String(40), default="")
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)   # purchase rate
    sales_rate: Mapped[float] = mapped_column(Float, default=0.0)  # intended retail
    discount: Mapped[float] = mapped_column(Float, default=0.0)     # line-level %
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0)     # %
    hsn_code: Mapped[str] = mapped_column(String(12), default="")
    # optical Rx captured on purchase lines (lens stocks, Rx blanks)
    rx_eye: Mapped[str] = mapped_column(String(4), default="")   # L/R per paper invoice
    rx_sph: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_cyl: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_axis: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    line_total: Mapped[float] = mapped_column(Float, default=0.0)


# --------------------------------------------------------------------- sales
class Sale(Base):
    __tablename__ = "sales"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")     # per-branch sequence e.g. SH01-000123
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    cashier_id: Mapped[int] = mapped_column(Integer, default=0)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prescription_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="completed")  # completed|refunded|partially_refunded
    seller_id: Mapped[int | None] = mapped_column(Integer, nullable=True)      # staff who made the sale
    consultant_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # lens consultant (staff)
    freelancer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # external promoter (if any)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    cost_total: Mapped[float] = mapped_column(Float, default=0.0)   # COGS at sale time
    payment_method: Mapped[str] = mapped_column(String(30), default="cash")  # cash|card|transfer|credit|mixed
    ref_sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # refund target
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)     # sales order delivery
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    shift_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SaleLine(Base):
    __tablename__ = "sale_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    sale_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0)
    incl_tax: Mapped[bool] = mapped_column(Boolean, default=False)   # the price includes GST (MRP)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    serial_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(160), default="")
    hsn_code: Mapped[str] = mapped_column(String(12), default="")  # as billed
    # optical Rx captured at POS (one line per lens / CL box)
    rx_eye: Mapped[str] = mapped_column(String(4), default="")   # od|os|ou
    rx_sph: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_cyl: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_axis: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_dia: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_bc: Mapped[float | None] = mapped_column(Float, nullable=True)


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    sale_id: Mapped[int] = mapped_column(Integer, index=True)
    method: Mapped[str] = mapped_column(String(30), default="cash")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    reference: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Shift(Base):
    """Cashier shift with cashup."""
    __tablename__ = "shifts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    cashier_id: Mapped[int] = mapped_column(Integer, default=0)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    opening_float: Mapped[float] = mapped_column(Float, default=0.0)
    counted_cash: Mapped[float | None] = mapped_column(Float, nullable=True)
    expected_cash: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|closed


# ---------------------------------------------------------------- accounting
class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    type: Mapped[str] = mapped_column(String(20))  # asset|liability|equity|income|expense
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = consolidated/all
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class JournalEntry(Base):
    """Immutable double-entry document. lines sum to zero."""
    __tablename__ = "journal_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    date: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    memo: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(40), default="manual")  # sale|grn|payment|payroll|depreciation|manual...
    ref_type: Mapped[str] = mapped_column(String(30), default="")
    ref_id: Mapped[int] = mapped_column(Integer, default=0)
    ref_uuid: Mapped[str] = mapped_column(String(32), default="")
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    posted_by: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class JournalLine(Base):
    __tablename__ = "journal_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    entry_id: Mapped[int] = mapped_column(Integer, index=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    debit: Mapped[float] = mapped_column(Float, default=0.0)
    credit: Mapped[float] = mapped_column(Float, default=0.0)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ---- costing dimensions (optional on every posting)
    cost_center_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    cost_element_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class Payable(Base):
    """Supplier invoice / AP open item."""
    __tablename__ = "payables"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    supplier_id: Mapped[int] = mapped_column(Integer, index=True)
    grn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    number: Mapped[str] = mapped_column(String(40), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    paid: Mapped[float] = mapped_column(Float, default=0.0)
    due_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|partial|paid
    invoice_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # purchase invoice link
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SalesOrder(Base):
    """Customer order awaiting delivery; converts delivered qty into Sales."""
    __tablename__ = "sales_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")      # SO-000123
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quotation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prescription_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Rx the lenses are made to
    patient_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # who the order is for
    seller_id: Mapped[int | None] = mapped_column(Integer, nullable=True)      # salesman (staff)
    consultant_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # lens consultant (staff)
    # discount limits: "" within the limit, pending|approved|rejected above it
    disc_state: Mapped[str] = mapped_column(String(12), default="")
    disc_ok_pct: Mapped[float] = mapped_column(Float, default=0.0)   # highest discount % allowed so far
    lab_wait: Mapped[str] = mapped_column(String(80), default="")    # lab to send to once approved
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|partial|completed|cancelled
    delivery_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|partial|delivered
    order_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expected_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    amount_paid: Mapped[float] = mapped_column(Float, default=0.0)   # invoiced so far
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    # where the order is on its way: draft|submitted_to_ho|sourcing|inward_qc|sent_to_lab|
    # outward_qc|in_transit_to_branch|ready_for_pickup|delivered (status stays as it was)
    workflow_stage: Mapped[str] = mapped_column(String(24), default="draft")
    is_customer_own_frame: Mapped[bool] = mapped_column(Boolean, default=False)
    cof_details: Mapped[str] = mapped_column(String(300), default="")  # brand, model, colour, condition
    parent_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    remake_type: Mapped[str] = mapped_column(String(20), default="")   # ""|doctor_remake|warranty_remake
    remake_reason: Mapped[str] = mapped_column(String(200), default="")
    cancel_state: Mapped[str] = mapped_column(String(12), default="")  # ""|pending_ho|approved|rejected
    cancel_reason: Mapped[str] = mapped_column(String(300), default="")
    cut_lens_fee: Mapped[float] = mapped_column(Float, default=0.0)
    # printed on the bill: names as typed (seller_id is set too when the salesman is on the staff list)
    seller_name: Mapped[str] = mapped_column(String(80), default="")
    billed_by: Mapped[str] = mapped_column(String(80), default="")
    remarks: Mapped[str] = mapped_column(String(500), default="")   # the staff's note on the whole order; note holds system text
    # ordered by the customer in the app: whose app account, and when the shop confirmed it
    app_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    app_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SalesOrderLine(Base):
    __tablename__ = "sales_order_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    delivered_qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0)
    incl_tax: Mapped[bool] = mapped_column(Boolean, default=False)   # the price includes GST (MRP)
    line_total: Mapped[float] = mapped_column(Float, default=0.0)
    # optical / paper-invoice fields (mirrors PurchaseInvoiceLine)
    brand: Mapped[str] = mapped_column(String(60), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    colour: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[str] = mapped_column(String(20), default="")
    barcode: Mapped[str] = mapped_column(String(40), default="")
    hsn_code: Mapped[str] = mapped_column(String(12), default="")
    rx_eye: Mapped[str] = mapped_column(String(4), default="")   # L/R or od|os|ou
    rx_sph: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_cyl: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_axis: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_pd: Mapped[str] = mapped_column(String(12), default="")
    disc_pct: Mapped[float] = mapped_column(Float, default=0.0)   # as typed; discount holds the amount
    special_details: Mapped[str] = mapped_column(Text, default="")  # JSON specifications for sourcing
    # staff asked head office to order this line even if the shop has stock
    force_order: Mapped[bool] = mapped_column(Boolean, default=False)


class StockReservation(Base):
    """Stock held at one shop for a sales order line, so it is not sold at the
    till or sent elsewhere. It moves with the goods (shop to head office for
    fitting and back) and ends consumed on delivery or released."""
    __tablename__ = "stock_reservations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    so_line_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)  # active|released|consumed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class QualityCheck(Base):
    """A check of goods: inward (raw lenses and frames as they reach head
    office), outward (finished glasses after the lab, against the Rx) or
    branch_transit (the parcel as it reaches the shop)."""
    __tablename__ = "quality_checks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    stage: Mapped[str] = mapped_column(String(16), index=True)   # inward|outward|branch_transit
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    lab_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    grn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stock_request_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    checklist_json: Mapped[str] = mapped_column(Text, default="{}")
    measured_rx_json: Mapped[str] = mapped_column(Text, default="{}")
    failure_reason: Mapped[str] = mapped_column(String(300), default="")
    checked_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AdvanceAllocation(Base):
    """Ledger row for advance money: +collect on receipt, -apply on invoice."""
    __tablename__ = "advance_allocations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)  # +collect / -apply
    method: Mapped[str] = mapped_column(String(20), default="cash")  # cash|card|upi|bank|apply
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FinancialYear(Base):
    """Apr-Mar accounting year; posting is blocked into closed years."""
    __tablename__ = "financial_years"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(20), default="")       # 2026-27
    start: Mapped[datetime] = mapped_column(DateTime)
    end: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open|closed
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class OpeningBalance(Base):
    """Brought-forward balance for an account at the start of a FY (debit+)."""
    __tablename__ = "opening_balances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    fy_id: Mapped[int] = mapped_column(Integer, index=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)


class Voucher(Base):
    """Formal cash/bank document (receipt, payment, contra); posts a JE."""
    __tablename__ = "vouchers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")      # RCT-000123
    kind: Mapped[str] = mapped_column(String(10), default="receipt")  # receipt|payment|contra
    mode: Mapped[str] = mapped_column(String(10), default="cash")     # cash|bank|upi|card
    to_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)  # contra target
    party_type: Mapped[str] = mapped_column(String(10), default="")   # customer|supplier|staff|other
    party_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    ref_type: Mapped[str] = mapped_column(String(30), default="")     # sale|purchase_invoice|...
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    voucher_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Receivable(Base):
    """Customer credit / AR open item."""
    __tablename__ = "receivables"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    number: Mapped[str] = mapped_column(String(40), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    paid: Mapped[float] = mapped_column(Float, default=0.0)
    due_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# -------------------------------------------------------------------- assets
class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    tag: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(60), default="equipment")
    asset_type_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    assigned_to: Mapped[str] = mapped_column(String(120), default="")  # custodian
    acquired_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    salvage: Mapped[float] = mapped_column(Float, default=0.0)
    life_months: Mapped[int] = mapped_column(Integer, default=60)
    method: Mapped[str] = mapped_column(String(20), default="straight_line")
    accumulated: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|disposed
    disposed_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    disposed_value: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# --------------------------------------------------------------------- staff
class Staff(Base):
    __tablename__ = "staff"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(60), default="sales")
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    phone: Mapped[str] = mapped_column(String(40), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    commission_rate: Mapped[float] = mapped_column(Float, default=0.0)  # fraction of sale line margin
    # ---- employee master / payroll
    emp_no: Mapped[str] = mapped_column(String(30), default="")        # EMP-001
    national_id: Mapped[str] = mapped_column(String(40), default="")   # aadhaar/NID
    designation: Mapped[str] = mapped_column(String(80), default="")
    joined_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    iban: Mapped[str] = mapped_column(String(40), default="")
    bank: Mapped[str] = mapped_column(String(80), default="")
    basic_salary: Mapped[float] = mapped_column(Float, default=0.0)
    housing_allow: Mapped[float] = mapped_column(Float, default=0.0)
    transport_allow: Mapped[float] = mapped_column(Float, default=0.0)
    other_allow: Mapped[float] = mapped_column(Float, default=0.0)
    gosi_rate: Mapped[float] = mapped_column(Float, default=0.12)  # EPF employee share (12% PF wages)
    advance_balance: Mapped[float] = mapped_column(Float, default=0.0) # salary advance owed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# -------------------------------------------------------------------- shift/HR
class Commission(Base):
    __tablename__ = "commissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)  # payee id (staff or freelancer)
    payee_type: Mapped[str] = mapped_column(String(12), default="staff")  # staff|freelancer
    kind: Mapped[str] = mapped_column(String(12), default="sale")  # sale|purchase|promo
    sale_id: Mapped[int] = mapped_column(Integer, default=0)
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    month: Mapped[str] = mapped_column(String(7), default="")  # YYYY-MM
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Freelancer(Base):
    """External sales promoter (not on payroll) earning incentives/commission."""
    __tablename__ = "freelancers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True, default="")
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(40), default="")
    id_number: Mapped[str] = mapped_column(String(40), default="")
    commission_rate: Mapped[float] = mapped_column(Float, default=0.0)  # of sale subtotal ex-tax
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------------------- transfers
class Transfer(Base):
    """Inter-shop stock transfer. qty only leaves source when received."""
    __tablename__ = "transfers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    from_shop: Mapped[int] = mapped_column(Integer, index=True)
    to_shop: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20), default="in_transit")  # in_transit|received|cancelled
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # goods of one sales order
    rate_pct: Mapped[float | None] = mapped_column(Float, nullable=True)  # the shop's rate when head office sent it


class TransferLine(Base):
    __tablename__ = "transfer_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    transfer_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # sold to the shop at; None: not a sale
    credited_qty: Mapped[float] = mapped_column(Float, default=0.0)         # of it given back or never arrived


class StockRequest(Base):
    """A shop asks the head office for stock. The head office sends it from
    another shop (a Transfer) or orders it from a supplier (a PurchaseOrder
    delivered to the shop)."""
    __tablename__ = "stock_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")       # REQ-000001
    ref_no: Mapped[str] = mapped_column(String(30), default="", index=True)  # HO-MAL-00001, once head office acts
    shop_id: Mapped[int] = mapped_column(Integer, index=True)          # the shop asking
    from_shop: Mapped[int | None] = mapped_column(Integer, nullable=True)  # where it is sent from
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # sales order behind it
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|sent|ordered|at_ho|received|rejected|cancelled
    note: Mapped[str] = mapped_column(String(300), default="")        # from the shop
    reply: Mapped[str] = mapped_column(String(300), default="")       # from the head office
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    po_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    handled_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class StockRequestLine(Base):
    __tablename__ = "stock_request_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    request_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    so_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MaterialReturn(Base):
    """Ordered goods a shop gives back: damaged, wrong, not needed any more.
    The head office accepts it (the goods leave the shop's stock) or not."""
    __tablename__ = "material_returns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="", index=True)  # RET-000001
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(String(30), default="")
    wants: Mapped[str] = mapped_column(String(20), default="replace")  # replace|credit
    outcome: Mapped[str] = mapped_column(String(20), default="")       # supplier|shop|scrap, once accepted
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|accepted|rejected|cancelled
    reply: Mapped[str] = mapped_column(String(300), default="")
    request_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    request_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    po_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    replacement_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the new stock request
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    handled_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Visit(Base):
    """One patient's visit: registered, eye test, doctor, shop, order."""
    __tablename__ = "visits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    token: Mapped[int] = mapped_column(Integer, default=0)   # 1, 2, 3… per shop per day
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    patient_id: Mapped[int] = mapped_column(Integer, index=True)
    stage: Mapped[str] = mapped_column(String(12), default="test")  # test|doctor|shop|ordered|done|left
    reason: Mapped[str] = mapped_column(String(200), default="")
    exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prescription_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diagnosis: Mapped[str] = mapped_column(String(300), default="")
    advice: Mapped[str] = mapped_column(Text, default="")
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recheck_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # free recheck after this order
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ---------------------------------------------------------------- sync engine
class ChangeLog(Base):
    """Outbox: every mutating transaction captured for sync."""
    __tablename__ = "change_log"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    branch_id: Mapped[str] = mapped_column(String(40), index=True)
    txn: Mapped[str] = mapped_column(String(40), index=True)      # transaction grouping
    entity: Mapped[str] = mapped_column(String(40))               # table name
    op: Mapped[str] = mapped_column(String(10))                   # insert|update|delete
    row_uuid: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    username: Mapped[str] = mapped_column(String(60), default="")
    payload: Mapped[str] = mapped_column(Text)                    # JSON row snapshot
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class UserSession(Base):
    """Persistent session store so restarts/upgrades preserve logins and revocations."""
    __tablename__ = "user_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    username: Mapped[str] = mapped_column(String(60))
    role: Mapped[str] = mapped_column(String(30))
    expires_at: Mapped[float] = mapped_column(Float, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FieldVersion(Base):
    """When each field of a row was last changed, and on which computer
    ("2026-12-13T10:04:05.123456|SH02"). The latest change to a field wins on
    every computer, whatever order the changes arrive in."""
    __tablename__ = "field_versions"
    entity: Mapped[str] = mapped_column(String(40), primary_key=True)
    row_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    field: Mapped[str] = mapped_column(String(60), primary_key=True)
    ts: Mapped[str] = mapped_column(String(60), default="")


class SyncState(Base):
    __tablename__ = "sync_state"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(String(200), default="")



# ===========================================================================
# PHASE 7 — gap-closure features
# ===========================================================================

# ------------------------------------------------------- assets (7A)
class AssetType(Base):
    """Fixed-asset class with default depreciation profile."""
    __tablename__ = "asset_types"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    life_months: Mapped[int] = mapped_column(Integer, default=60)
    method: Mapped[str] = mapped_column(String(20), default="straight_line")  # straight_line|reducing_balance
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class AssetMaintenance(Base):
    """Service/maintenance log per asset (cost posts to repairs expense)."""
    __tablename__ = "asset_maintenance"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    performed_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    description: Mapped[str] = mapped_column(String(200), default="")
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    vendor: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- CRM (7B)
class CommunicationLog(Base):
    """Manual contact history: call / WhatsApp / visit notes per customer."""
    __tablename__ = "communication_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    channel: Mapped[str] = mapped_column(String(20), default="call")  # call|whatsapp|sms|email|visit
    direction: Mapped[str] = mapped_column(String(10), default="out")  # in|out
    note: Mapped[str] = mapped_column(Text, default="")
    staff_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ShopNotice(Base):
    """A message from head office to a shop's staff (e.g. a purchase order
    was sent, with its expected date and tracking number)."""
    __tablename__ = "shop_notices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(30), default="info")
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    read_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MessageTemplate(Base):
    """Reusable message bodies: {name}, {shop}, {number}, {total} placeholders."""
    __tablename__ = "message_templates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(40), unique=True)   # recall|ready|birthday|custom...
    name: Mapped[str] = mapped_column(String(80))
    body: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class MessageLog(Base):
    """Every outbound message (SMS/WhatsApp) actually sent or queued."""
    __tablename__ = "message_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    template_code: Mapped[str] = mapped_column(String(40), default="")
    channel: Mapped[str] = mapped_column(String(20), default="sms")
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="sent")  # queued|sent|failed
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CustomerFeedback(Base):
    """Post-sale satisfaction rating (1..5) with comment."""
    __tablename__ = "customer_feedback"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    rating: Mapped[int] = mapped_column(Integer, default=5)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- accounting (7C)
class RecurringJournal(Base):
    """Template journal posted monthly with one click (rent, GOSI, internet)."""
    __tablename__ = "recurring_journals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    memo: Mapped[str] = mapped_column(String(200), default="")
    day_of_month: Mapped[int] = mapped_column(Integer, default=1)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lines_json: Mapped[str] = mapped_column(Text, default="[]")  # [[code, debit, credit],...]
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_posted_month: Mapped[str] = mapped_column(String(7), default="")  # YYYY-MM
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class BankTx(Base):
    """Bank statement line for reconciliation against ledger payments."""
    __tablename__ = "bank_txs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    tx_date: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)  # +credit(bank in) / -debit(out)
    reference: Mapped[str] = mapped_column(String(80), default="")
    matched_payment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="unmatched")  # unmatched|matched
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PettyCashTx(Base):
    """Petty-cash wallet per shop: top-ups and expenses."""
    __tablename__ = "petty_cash_txs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    tx_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    kind: Mapped[str] = mapped_column(String(10), default="expense")  # topup|expense
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    description: Mapped[str] = mapped_column(String(200), default="")
    account_code: Mapped[str] = mapped_column(String(20), default="")  # expense account
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Budget(Base):
    """Monthly budget per shop per account code (expense or income)."""
    __tablename__ = "budgets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = all
    account_code: Mapped[str] = mapped_column(String(20))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- costing (7D)
# CostElement already exists (L430) with allocation_basis — reuse it.


# ------------------------------------------------------- taxation (7F)
class TaxSettings(Base):
    """Single-row tax configuration (VAT rate, invoice numbering)."""
    __tablename__ = "tax_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vat_rate: Mapped[float] = mapped_column(Float, default=0.15)
    tax_invoice_prefix: Mapped[str] = mapped_column(String(10), default="TINV")
    next_tax_invoice_no: Mapped[int] = mapped_column(Integer, default=1)
    business_name: Mapped[str] = mapped_column(String(120), default="")
    vat_number: Mapped[str] = mapped_column(String(30), default="")
    hsn_digits: Mapped[int] = mapped_column(Integer, default=4)   # 4 up to Rs 5 crore turnover, 6 above


# ------------------------------------------------------- HR (7G)
class LeaveRequest(Base):
    """Employee leave: annual/sick/unpaid with approval workflow."""
    __tablename__ = "leave_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="annual")  # annual|sick|unpaid
    start_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    end_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    days: Mapped[float] = mapped_column(Float, default=1.0)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|rejected
    note: Mapped[str] = mapped_column(String(200), default="")
    decided_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class LeaveBalance(Base):
    """Annual entitlement & usage per staff per year."""
    __tablename__ = "leave_balances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    year: Mapped[int] = mapped_column(Integer)
    entitlement: Mapped[float] = mapped_column(Float, default=21.0)
    __table_args__ = (UniqueConstraint("staff_id", "year"),)


class StaffDocument(Base):
    """Iqama / passport / certificate expiry tracking."""
    __tablename__ = "staff_documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    doc_type: Mapped[str] = mapped_column(String(40), default="aadhaar")  # aadhaar|passport|certificate|contract
    number: Mapped[str] = mapped_column(String(80), default="")
    expires_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AttendanceDay(Base):
    """One day attendance: present/late/absent/leave."""
    __tablename__ = "attendance_days"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    day: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    status: Mapped[str] = mapped_column(String(12), default="present")  # present|late|absent|leave|off
    minutes_late: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(120), default="")
    __table_args__ = (UniqueConstraint("staff_id", "day"),)


class StaffLoan(Base):
    """Advance / loan with monthly installment schedule."""
    __tablename__ = "staff_loans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    staff_id: Mapped[int] = mapped_column(Integer, index=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    monthly_installment: Mapped[float] = mapped_column(Float, default=0.0)
    months: Mapped[int] = mapped_column(Integer, default=1)
    paid_months: Mapped[int] = mapped_column(Integer, default=0)
    outstanding: Mapped[float] = mapped_column(Float, default=0.0)
    start_month: Mapped[str] = mapped_column(String(7), default="")  # YYYY-MM
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- inventory (7J)
class PurchaseRackCount(Base):
    """Physical units in one incoming group. Independent of shelf balances."""
    __tablename__ = "purchase_rack_counts"
    __table_args__ = (UniqueConstraint("po_id", "rack"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    po_id: Mapped[int] = mapped_column(Integer, index=True)
    rack: Mapped[str] = mapped_column(String(20))
    quantities: Mapped[dict] = mapped_column(JSON)
    count_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # the day it was counted
    updated_by: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class StockCount(Base):
    """Cycle count header with variance adjustment posting."""
    __tablename__ = "stock_counts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    count_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|posted
    lines_json: Mapped[str] = mapped_column(Text, default="[]")
    # lines: [{product_id, name, system_qty, counted_qty, unit_cost, variance}]
    variance_value: Mapped[float] = mapped_column(Float, default=0.0)
    rack: Mapped[str] = mapped_column(String(20), default="")  # Verify Stock: the rack counted ("-": no rack); "": whole shop
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    posted_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ProductRack(Base):
    """Where a product is kept in a shop. One row per shop and product (the
    newest counts, should two computers each add one); blank: no rack."""
    __tablename__ = "product_racks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    rack: Mapped[str] = mapped_column(String(20), default="", index=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- pricing (7K)
class Promotion(Base):
    """Date-ranged promotion per shop: % or fixed amount off a product."""
    __tablename__ = "promotions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = all shops
    kind: Mapped[str] = mapped_column(String(10), default="percent")  # percent|fixed
    value: Mapped[float] = mapped_column(Float, default=0.0)
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = all products
    brand_id: Mapped[int | None] = mapped_column(Integer, nullable=True)    # or whole brand
    starts_on: Mapped[datetime] = mapped_column(DateTime, default=now)
    ends_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PriceChange(Base):
    """Audit of retail price edits (who/when/old/new)."""
    __tablename__ = "price_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    old_price: Mapped[float] = mapped_column(Float, default=0.0)
    new_price: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(String(200), default="")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SyncIdMap(Base):
    """Remote (shop) PK -> local PK mapping per entity, for merge remapping."""
    __tablename__ = "sync_id_map"
    __table_args__ = (UniqueConstraint("shop_code", "entity", "remote_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_code: Mapped[str] = mapped_column(String(16), index=True)
    entity: Mapped[str] = mapped_column(String(40), index=True)
    remote_id: Mapped[int] = mapped_column(Integer)
    local_id: Mapped[int] = mapped_column(Integer)


class MergeLog(Base):
    """HQ-side audit of applied changesets."""
    __tablename__ = "merge_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_code: Mapped[str] = mapped_column(String(20))
    txn: Mapped[str] = mapped_column(String(40))
    entity: Mapped[str] = mapped_column(String(40))
    row_uuid: Mapped[str] = mapped_column(String(32))
    op: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="applied")  # applied|conflict|rejected
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Referral(Base):
    """Customer-referred-customer tracking with loyalty reward."""
    __tablename__ = "referrals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    referrer_id: Mapped[int] = mapped_column(Integer, index=True)   # existing customer
    referred_id: Mapped[int] = mapped_column(Integer, index=True)   # new customer
    reward_points: Mapped[int] = mapped_column(Integer, default=100)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|rewarded
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# =================================================================== Phase 8
class Quotation(Base):
    """Pre-sale quotation; convertible to a Sale."""
    __tablename__ = "quotations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")     # QT-SH01-000123
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prescription_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|won|lost|expired
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    note: Mapped[str] = mapped_column(String(300), default="")
    valid_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # set on conversion
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # set on SO conversion
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class QuotationLine(Base):
    __tablename__ = "quotation_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    quotation_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    price: Mapped[float] = mapped_column(Float, default=0.0)
    discount: Mapped[float] = mapped_column(Float, default=0.0)
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0)
    incl_tax: Mapped[bool] = mapped_column(Boolean, default=False)   # the price includes GST (MRP)
    # optical Rx quoted for this line
    rx_eye: Mapped[str] = mapped_column(String(4), default="")
    rx_sph: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_cyl: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_axis: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_add: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_dia: Mapped[float | None] = mapped_column(Float, nullable=True)
    rx_bc: Mapped[float | None] = mapped_column(Float, nullable=True)


class CustomerAdvance(Base):
    """Advance received from a customer; applied against future sales."""
    __tablename__ = "customer_advances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # order it was taken on
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    applied: Mapped[float] = mapped_column(Float, default=0.0)
    refunded: Mapped[float] = mapped_column(Float, default=0.0)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # sale that consumed it
    method: Mapped[str] = mapped_column(String(20), default="")  # how it was paid: cash|card|wallet|bank
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CreditNote(Base):
    """Formal return/refund document with GST reversal and GL posting."""
    __tablename__ = "credit_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")     # CN-SH01-000123
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    refund_method: Mapped[str] = mapped_column(String(20), default="cash")
    status: Mapped[str] = mapped_column(String(20), default="posted")  # pending|posted
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class ApprovalRule(Base):
    """Configurable approval threshold, e.g. discount_pct > 10 -> manager."""
    __tablename__ = "approval_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(80))
    trigger: Mapped[str] = mapped_column(String(30))     # discount_pct|refund_amount|stock_adj_amount|credit_sale
    comparator: Mapped[str] = mapped_column(String(10), default=">")  # > | >=
    threshold: Mapped[float] = mapped_column(Float, default=0.0)
    approver_role: Mapped[str] = mapped_column(String(30), default="manager")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trigger: Mapped[str] = mapped_column(String(30), default="")
    entity: Mapped[str] = mapped_column(String(30), default="")   # sale|credit_note|stock_adjust
    entity_id: Mapped[int] = mapped_column(Integer, default=0)
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    requested_by: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    detail: Mapped[str] = mapped_column(String(300), default="")
    ref: Mapped[str] = mapped_column(String(64), default="", index=True)   # the till cart it is for
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|rejected|cancelled|used
    decided_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TaskItem(Base):
    """Follow-up / service desk task."""
    __tablename__ = "task_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(30), default="call")  # call|dues|order_delay|warranty|appointment|other
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assigned_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    priority: Mapped[str] = mapped_column(String(10), default="normal")  # low|normal|high
    due_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|done|cancelled
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CorporateAccount(Base):
    """Company / school / institution with contract pricing and consolidated billing."""
    __tablename__ = "corporate_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20), default="company")  # company|school|hospital|government
    contact_person: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(200), default="")
    state: Mapped[str] = mapped_column(String(40), default="Kerala")
    gstin: Mapped[str] = mapped_column(String(20), default="")
    discount_pct: Mapped[float] = mapped_column(Float, default=0.0)   # contracted discount
    credit_days: Mapped[int] = mapped_column(Integer, default=30)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Camp(Base):
    """Eye camp / screening event."""
    __tablename__ = "camps"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20), default="community")  # community|school|corporate
    shop_id: Mapped[int] = mapped_column(Integer, default=1)   # host branch
    corporate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    location: Mapped[str] = mapped_column(String(160), default="")
    start_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    end_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="planned")  # planned|active|closed
    staff_json: Mapped[str] = mapped_column(Text, default="[]")   # [staff ids]
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CampLead(Base):
    """Person screened at a camp; converts to a customer on order."""
    __tablename__ = "camp_leads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    camp_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(40), default="")
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vision_note: Mapped[str] = mapped_column(String(200), default="")   # screening result
    referral_needed: Mapped[bool] = mapped_column(Boolean, default=False)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # after conversion
    converted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FranchiseAgreement(Base):
    """Royalty terms for a franchised branch."""
    __tablename__ = "franchise_agreements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    franchisee_name: Mapped[str] = mapped_column(String(160), default="")
    royalty_pct: Mapped[float] = mapped_column(Float, default=5.0)  # % of net sales
    fixed_monthly: Mapped[float] = mapped_column(Float, default=0.0)
    marketing_pct: Mapped[float] = mapped_column(Float, default=0.0)
    start_date: Mapped[datetime] = mapped_column(DateTime, default=now)
    end_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ContactLensSubscription(Base):
    """Recurring contact-lens replenishment plan."""
    __tablename__ = "cl_subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    shop_id: Mapped[int] = mapped_column(Integer, default=1)
    cycle_months: Mapped[int] = mapped_column(Integer, default=1)
    qty_per_cycle: Mapped[float] = mapped_column(Float, default=1.0)
    next_due: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|paused|cancelled
    last_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AssetCalibration(Base):
    """Calibration / AMC record for equipment assets."""
    __tablename__ = "asset_calibrations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="calibration")  # calibration|amc
    vendor: Mapped[str] = mapped_column(String(120), default="")
    last_done: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_due: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    certificate_no: Mapped[str] = mapped_column(String(60), default="")
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Backorder(Base):
    """Customer-committed qty the shop could not serve from stock at POS.

    Created automatically when a POS sale line exceeds stock-on-hand
    (the 'sell anyway / backorder' path). Fulfilled when a GRN receives
    the product into the same shop; procured via create_purchase_orders().
    """
    __tablename__ = "backorders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), default="")   # BO-000123
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    sale_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sale_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    qty: Mapped[float] = mapped_column(Float, default=1.0)
    qty_received: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|ordered|received|cancelled
    po_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AccessRule(Base):
    """Web-configurable role -> screen permission override.

    One row per (role, path). allowed=True grants a screen the role would not
    have by default; allowed=False revokes a screen the role would have by
    default. Absent row = default policy from auth.ROLE_PERMS. Admin is always
    allowed and needs no rules.
    """
    __tablename__ = "access_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    role: Mapped[str] = mapped_column(String(30), index=True)
    path: Mapped[str] = mapped_column(String(200), index=True)
    allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class LabelSetting(Base):
    """Barcode label layout. shop_id NULL is the company default; a shop
    with its own row prints with that instead. data is the settings JSON
    (see services/labels.py)."""
    __tablename__ = "label_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    data: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


# ------------------------------------------------------------ head office supply
class Franchise(Base):
    """A franchised store: a separate business head office sells stock to.
    It does not sign in; it follows its parcels from a tracking link."""
    __tablename__ = "franchises"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True)          # FR01
    name: Mapped[str] = mapped_column(String(120))
    owner: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    place: Mapped[str] = mapped_column(String(80), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    gstin: Mapped[str] = mapped_column(String(20), default="")
    state: Mapped[str] = mapped_column(String(40), default="Kerala")
    markup_pct: Mapped[float] = mapped_column(Float, default=0.0)       # price filled in = cost + this %
    note: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FranchiseSupply(Base):
    """Stock head office sells and sends to a franchise: its bill and parcel."""
    __tablename__ = "franchise_supplies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)        # FS-000001
    franchise_id: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20), default="sent")     # sent|cancelled
    subtotal: Mapped[float] = mapped_column(Float, default=0.0)
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    cost_total: Mapped[float] = mapped_column(Float, default=0.0)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FranchiseSupplyLine(Base):
    __tablename__ = "franchise_supply_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    supply_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)        # before GST
    tax_rate: Mapped[float] = mapped_column(Float, default=0.0)          # 0.12 = 12 %
    tax: Mapped[float] = mapped_column(Float, default=0.0)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)


class FranchisePayment(Base):
    __tablename__ = "franchise_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    franchise_id: Mapped[int] = mapped_column(Integer, index=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    method: Mapped[str] = mapped_column(String(20), default="bank")
    ref: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(String(200), default="")
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ShopPayment(Base):
    """Money a shop paid head office for the stock it was sold. Never deleted:
    a wrong one is cancelled, with the reason (services/shop_supply.py)."""
    __tablename__ = "shop_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    number: Mapped[str] = mapped_column(String(30), unique=True)        # SP-000001
    shop_id: Mapped[int] = mapped_column(Integer, index=True)           # the shop that paid
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    method: Mapped[str] = mapped_column(String(20), default="bank")
    ref: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(String(200), default="")
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    status: Mapped[str] = mapped_column(String(12), default="paid")     # paid|cancelled
    cancel_reason: Mapped[str] = mapped_column(String(200), default="")
    cancelled_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Shipment(Base):
    """A parcel leaving a shop or head office, with the code the receiver
    follows it by. kind transfer: to one of our shops (ref_id: transfer);
    franchise: to a franchise (ref_id: franchise supply)."""
    __tablename__ = "shipments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)   # TRK-7KQ3M9XP
    kind: Mapped[str] = mapped_column(String(12), index=True)
    ref_id: Mapped[int] = mapped_column(Integer, index=True)
    from_name: Mapped[str] = mapped_column(String(120), default="")
    to_name: Mapped[str] = mapped_column(String(120), default="")
    courier: Mapped[str] = mapped_column(String(60), default="")
    courier_ref: Mapped[str] = mapped_column(String(80), default="")      # the courier's own number (AWB)
    status: Mapped[str] = mapped_column(String(16), default="packed")     # packed|in_transit|received|cancelled
    problem: Mapped[str] = mapped_column(String(300), default="")         # short or damaged on arrival
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_by: Mapped[str] = mapped_column(String(120), default="")


class ShipmentEvent(Base):
    __tablename__ = "shipment_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shipment_id: Mapped[int] = mapped_column(Integer, index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now)
    status: Mapped[str] = mapped_column(String(16), default="")
    note: Mapped[str] = mapped_column(String(300), default="")


class StockCheck(Base):
    """Goods bought in for head office's own stock, waiting for their check
    before head office may give them out. Goods bought for a shop's request
    are checked on the request instead."""
    __tablename__ = "stock_checks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    grn_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    ok_qty: Mapped[float] = mapped_column(Float, default=0.0)
    failed_qty: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(12), default="waiting", index=True)   # waiting|done
    reason: Mapped[str] = mapped_column(String(300), default="")
    return_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ParcelProblem(Base):
    """Something damaged or missing when a parcel was opened: head office
    chases it until it is found, the courier pays a claim, or it is written off."""
    __tablename__ = "parcel_problems"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    shipment_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shop_id: Mapped[int] = mapped_column(Integer, index=True)            # where it was opened
    from_shop: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(12), default="damaged")     # damaged|missing
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    value: Mapped[float] = mapped_column(Float, default=0.0)             # at cost
    damage_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    # open|claimed|recovered|found|written_off
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)
    claim_ref: Mapped[str] = mapped_column(String(80), default="")
    claim_amount: Mapped[float] = mapped_column(Float, default=0.0)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    recovered: Mapped[float] = mapped_column(Float, default=0.0)
    outcome: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# -------------------------------------------------------------- customer app
class AppAccount(Base):
    """A customer's sign-in for the customer app. It points at their customer
    record, but until the shop gives them a code (confirmed_at) it shows only
    what they did in the app: anyone can type somebody else's phone number."""
    __tablename__ = "app_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # the shop they picked
    phone: Mapped[str] = mapped_column(String(40), default="")
    phone_key: Mapped[str] = mapped_column(String(48), unique=True)   # its last 10 digits; one account each
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    name: Mapped[str] = mapped_column(String(120), default="")
    gender: Mapped[str] = mapped_column(String(10), default="")
    place: Mapped[str] = mapped_column(String(80), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    birth_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    new_customer: Mapped[bool] = mapped_column(Boolean, default=False)   # signing up made the customer record
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    code: Mapped[str] = mapped_column(String(12), default="")            # from the shop, works once
    code_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AppSession(Base):
    """A phone signed in to the customer app (main computer only)."""
    __tablename__ = "app_sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AppRxPhoto(Base):
    """A photo of a paper prescription sent with an app order. Kept as text so
    it travels to the shop's own computer with the order."""
    __tablename__ = "app_rx_photos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True, default=uid)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    item: Mapped[str] = mapped_column(String(160), default="")     # which glasses it is for
    data: Mapped[str] = mapped_column(Text, default="")            # base64
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ProductPhoto(Base):
    """A product's photo for the customer app; the file is in data/product_photos
    on the main computer, which is the one that serves the app."""
    __tablename__ = "product_photos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    file: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
