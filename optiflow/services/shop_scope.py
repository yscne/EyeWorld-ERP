"""An account tied to one shop sees only that shop.

Pages opened by such an account read through their own database connections,
where each table below is covered by a temporary view holding only the shop's
rows. Every list, total, export, search and direct link is limited that way,
whatever query a page uses, and a new page is limited without doing anything.

Saving still works on the full tables (numbers, stock and ledgers run across
shops): what a save may touch is checked by `may_open` here and by
web.require_shop / web.posted_shop_id in the routes.

Shared on purpose: products, prices, suppliers, taxes, the names of the shops.

A patient belongs to the shops where they were added or have any record. One
known only to another shop is found by typing their whole phone or MRD number,
so nobody is registered twice; only their details show, not what they did there.
"""
from __future__ import annotations

import threading
import time

from sqlalchemy import event, text

from ..db import _make_engine, get_engine, session_scope

S = "{s}"          # the shop's id, filled in when the views are made
OWN = f"shop_id = {S}"
OWN_OR_ALL = f"(shop_id = {S} OR shop_id IS NULL OR shop_id = 0)"

# records that show a customer has been at the shop
CUSTOMER_TRAILS = ("sales", "sales_orders", "visits", "eye_exams", "prescriptions", "contact_lens_rx",
                   "service_tickets", "warranties", "insurance_claims", "lab_jobs", "appointments",
                   "medical_prescriptions", "quotations", "customer_advances", "customer_feedback",
                   "cl_subscriptions", "communication_logs", "message_logs", "loyalty_entries")


def _in(parent: str, col: str, where: str) -> str:
    return f"{col} IN (SELECT id FROM main.{parent} WHERE {where})"


_LAB = f"({OWN} OR lab_shop_id = {S})"
_ORDER = f"({OWN} OR id IN (SELECT order_id FROM main.lab_jobs WHERE lab_shop_id = {S}))"
_REQUEST = f"({OWN} OR from_shop = {S})"
_TRANSFER = f"(from_shop = {S} OR to_shop = {S})"
_ORDER_LINE = _in("sales_orders", "order_id", _ORDER)
_REQUEST_LINE = _in("stock_requests", "request_id", _REQUEST)
# head office buys for a shop's request: the shop follows its own lines of that purchase
_PO_LINE = (f"({_in('purchase_orders', 'po_id', OWN)}"
            f" OR request_line_id IN (SELECT id FROM main.stock_request_lines WHERE {_REQUEST_LINE})"
            f" OR source_so_line_id IN (SELECT id FROM main.sales_order_lines WHERE {_ORDER_LINE}))")
_PO = f"({OWN} OR id IN (SELECT po_id FROM main.po_lines WHERE {_PO_LINE}))"


def _rules(tables: dict[str, set[str]]) -> dict[str, str]:
    """Table name -> which of its rows the shop sees."""
    cust = f"(shop_id = {S} OR shop_knows_customer(id)" + "".join(
        f" OR id IN (SELECT customer_id FROM main.{t} WHERE "
        f"{_LAB if t == 'lab_jobs' else OWN} AND customer_id IS NOT NULL)"
        for t in CUSTOMER_TRAILS) + ")"
    rules = {
        "customers": cust,
        "patients": _in("customers", "customer_id", cust),
        "prescriptions": f"({OWN} OR (coalesce(shop_id, 0) = 0 AND {_in('customers', 'customer_id', cust)})"
                         f" OR id IN (SELECT prescription_id FROM main.lab_jobs WHERE lab_shop_id = {S}))",
        "referrals": f"({_in('customers', 'referrer_id', cust)} OR {_in('customers', 'referred_id', cust)})",
        "lab_jobs": _LAB, "sales_orders": _ORDER, "sales_order_lines": _ORDER_LINE,
        "stock_requests": _REQUEST, "stock_request_lines": _REQUEST_LINE,
        "transfers": _TRANSFER, "transfer_lines": _in("transfers", "transfer_id", _TRANSFER),
        "shipments": f"((kind = 'transfer' AND {_in('transfers', 'ref_id', _TRANSFER)})"
                     f" OR (kind = 'return' AND {_in('sales_orders', 'ref_id', _ORDER)}))",
        "purchase_orders": _PO, "po_lines": _PO_LINE,
        "stock_reservations": f"({OWN} OR {_ORDER_LINE})",
        "parcel_problems": f"({OWN} OR from_shop = {S})",
        "quality_checks": f"({_ORDER_LINE} OR {_in('lab_jobs', 'lab_job_id', _LAB)} OR {_in('grns', 'grn_id', OWN)}"
                          f" OR {_in('stock_requests', 'stock_request_id', _REQUEST)}"
                          f" OR {_in('transfers', 'transfer_id', _TRANSFER)})",
        # a customer's app account shows wherever the customer does
        "app_accounts": _in("customers", "customer_id", cust), "app_rx_photos": _ORDER_LINE,
        "payables": f"({_in('grns', 'grn_id', OWN)} OR {_in('purchase_invoices', 'invoice_id', OWN)})",
        "journal_lines": f"({OWN} OR (shop_id IS NULL AND {_in('journal_entries', 'entry_id', OWN)}))",
        "opening_balances": "0",       # the whole company's
        # 0 or blank: meant for every shop
        **{t: OWN_OR_ALL for t in ("staff", "doctors", "accounts", "promotions", "label_settings",
                                   "approval_requests", "task_items")},
    }
    # rows that hang under a document of the shop
    rules["shipment_events"] = f"shipment_id IN (SELECT id FROM main.shipments WHERE {rules['shipments']})"
    parents = {"sale_lines": ("sales", "sale_id"), "payments": ("sales", "sale_id"),
               "receivables": ("sales", "sale_id"), "grn_lines": ("grns", "grn_id"),
               "purchase_invoice_lines": ("purchase_invoices", "invoice_id"),
               "quotation_lines": ("quotations", "quotation_id"),
               "medical_prescription_lines": ("medical_prescriptions", "prescription_id"),
               "camp_leads": ("camps", "camp_id"), "asset_maintenance": ("assets", "asset_id"),
               "asset_calibrations": ("assets", "asset_id")}
    rules.update({t: _in(parent, col, OWN) for t, (parent, col) in parents.items()})
    rules.update({t: _in("staff", "staff_id", OWN_OR_ALL) for t in (
        "attendance_days", "leave_requests", "leave_balances", "staff_documents", "staff_loans")})
    rules["so_purchase_links"] = _in("sales_orders", "sales_order_id", _ORDER)
    # everything else that names its shop
    for t, cols in tables.items():
        if "shop_id" in cols and t not in rules and t != "users":
            rules[t] = OWN
    return rules


def rules() -> dict[str, str]:
    from ..models import Base
    tables = {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}
    out = _rules(tables)
    missing = (set(out) | set(CUSTOMER_TRAILS) | set(RECORDS.values())) - set(tables)
    if missing:
        raise RuntimeError(f"shop_scope names tables that do not exist: {sorted(missing)}")
    return out


# ------------------------------------------------- patients of another shop, looked up by number
KNOWN_FOR = 1800.0        # seconds a looked-up patient stays open while they are registered
_known: dict[tuple[int, int], float] = {}
_lock = threading.RLock()


def _knows(shop_id: int, customer_id) -> int:
    return int(_known.get((shop_id, customer_id), 0) > time.monotonic())


def look_up(db, typed: str) -> None:
    """Open the patient whose whole phone or MRD number was typed, whichever shop knows them."""
    shop_id = db.info.get("only_shop")
    typed = (typed or "").strip()
    if not shop_id or not typed:
        return
    from sqlalchemy import func, or_, select
    from ..models import Customer, Patient
    from .customers import _phone_match, digits_of
    conds = [Customer.id.in_(select(Patient.customer_id).where(
        Patient.mrd_no != "", func.upper(Patient.mrd_no) == typed.upper()))]
    digits = digits_of(typed)
    if len(digits) >= 10:
        conds.append(_phone_match(digits))
    now = time.monotonic()
    with session_scope() as full:
        ids = full.execute(select(Customer.id).where(or_(*conds)).limit(5)).scalars().all()
    with _lock:
        for key in [k for k, until in _known.items() if until < now]:
            _known.pop(key, None)
        for cid in ids:
            _known[(shop_id, cid)] = now + KNOWN_FOR


# ------------------------------------------------------------------------------- connections
_engines: dict[tuple[str, int], object] = {}


def engine_for(shop_id: int):
    """Connections that hold only this shop's rows."""
    shop_id = int(shop_id)
    path = str(get_engine("main").url.database)
    with _lock:
        eng = _engines.get((path, shop_id))
        if eng is None:
            eng = _engines[(path, shop_id)] = _make_engine(f"sqlite:///{path}")
            views = [f'CREATE TEMP VIEW "{t}" AS SELECT * FROM main."{t}" WHERE {where.format(s=shop_id)}'
                     for t, where in rules().items()]

            @event.listens_for(eng, "connect")
            def _cover(dbapi_conn, _rec):
                dbapi_conn.create_function("shop_knows_customer", 1, lambda cid: _knows(shop_id, cid))
                cur = dbapi_conn.cursor()
                for v in views:
                    cur.execute(v)
                cur.close()
        return eng


# pages that only read, though they are sent as a form
READING_POSTS = {"/reports/builder/run"}


def limit(db, user, request) -> None:
    """From here on this request's session shows only the user's shop."""
    db.info["at_shop"] = user.shop_id or _picked(request)
    if user.shop_id and (request.method in ("GET", "HEAD") or request.url.path in READING_POSTS):
        db.close()         # nothing read so far may stay in the session
        db.bind = engine_for(user.shop_id)
        db.info["only_shop"] = user.shop_id


def _picked(request) -> int | None:
    from . import node
    if node.is_shop():
        return node.node_number()
    raw = request.cookies.get("of_shop", "")
    return int(raw) if raw.isascii() and raw.isdigit() and int(raw) else None


# ------------------------------------------------------------- one record, opened by its number
# (start of the route, name of its number) -> table
RECORDS: dict[tuple[str, str], str] = {
    ("/customers/", "cid"): "customers", ("/api/customers/", "cid"): "customers", ("/api/patients/", "pid"): "patients",
    ("/orders/convert/", "qid"): "quotations", ("/orders/", "order_id"): "sales_orders",
    ("/head-office/orders/", "order_id"): "sales_orders", ("/quotations/", "qid"): "quotations",
    ("/pos/", "sale_id"): "sales", ("/payments/", "sale_id"): "sales", ("/advances/", "adv_id"): "customer_advances",
    ("/exams/", "exam_id"): "eye_exams", ("/prescriptions/", "rx_id"): "medical_prescriptions",
    ("/visits/", "vid"): "visits", ("/appointments/", "aid"): "appointments",
    ("/lab/jobs/", "jid"): "lab_jobs", ("/service/tickets/", "tid"): "service_tickets",
    ("/warranty/", "wid"): "warranties", ("/insurance/claims/", "clid"): "insurance_claims",
    ("/subscriptions/", "sid"): "cl_subscriptions", ("/referrals/", "rid"): "referrals",
    ("/camps/leads/", "lid"): "camp_leads", ("/camps/", "cid"): "camps",
    ("/purchasing/invoices/", "inv_id"): "purchase_invoices", ("/purchasing/", "po_id"): "purchase_orders",
    ("/transfers/", "tid"): "transfers", ("/stock-requests/", "rid"): "stock_requests",
    ("/returns/", "rid"): "material_returns", ("/backorders/", "bo_id"): "backorders",
    ("/counts/", "cid"): "stock_counts", ("/inventory/damages/", "damage_id"): "damages",
    ("/assets/", "aid"): "assets", ("/staff/", "sid"): "staff", ("/hr/leave/", "lid"): "leave_requests",
    ("/payroll/", "run_id"): "payroll_runs", ("/payslip/", "slip_id"): "payslips",
    ("/vouchers/", "voucher_id"): "vouchers", ("/accounting/payables/", "pid"): "payables",
    ("/accounting/receivables/", "rid"): "receivables", ("/recon/", "txid"): "bank_txs",
    ("/recurring/", "rid"): "recurring_journals", ("/approvals/", "rid"): "approval_requests",
    ("/api/pos/discount-approval/", "rid"): "approval_requests", ("/tasks/", "tid"): "task_items",
    ("/notices/", "nid"): "shop_notices", ("/promotions/", "pid"): "promotions",
}


def table_of(route_path: str, names) -> tuple[str, str] | None:
    """(name of the number, table) of the record a route opens."""
    best = max(((start, name) for start, name in RECORDS if name in names and route_path.startswith(start)),
               key=lambda k: len(k[0]), default=None)
    return (best[1], RECORDS[best]) if best else None


def may_open(user, request) -> bool:
    """False when the address names a record of another shop. A number that does
    not exist at all is left to the page to answer."""
    if not user.shop_id or not request.path_params:
        return True
    if request.url.path.startswith("/shops/"):
        return str(request.path_params.get("shop_id", user.shop_id)) == str(user.shop_id)
    hit = table_of(getattr(request.scope.get("route"), "path", ""), request.path_params)
    if hit is None or not str(request.path_params[hit[0]]).isdigit():
        return True
    name, table = hit
    rid = {"id": int(request.path_params[name])}
    with engine_for(user.shop_id).connect() as conn:
        if conn.execute(text(f'SELECT 1 FROM temp."{table}" WHERE id = :id'), rid).first():
            return True
        return conn.execute(text(f'SELECT 1 FROM main."{table}" WHERE id = :id'), rid).first() is None


# ------------------------------------------------------------------------------------ new rows
def install() -> None:
    """A new customer remembers the shop they were added in."""
    from sqlalchemy.orm import object_session
    from ..models import Customer

    if getattr(install, "done", False):
        return
    install.done = True

    @event.listens_for(Customer, "before_insert")
    def _home_shop(_mapper, _conn, cust):
        s = object_session(cust)
        if cust.shop_id is None and s is not None:
            cust.shop_id = s.info.get("at_shop")
