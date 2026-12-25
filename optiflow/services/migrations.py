"""Lightweight runtime migrations for existing SQLite databases.

create_all() only adds missing TABLES; it never adds columns to tables that
already exist. When a phase ships new columns on existing tables, the additive
list below ALTERs them in on startup so old nodes (e.g. an HQ database created
before the finance phase) keep working without a rebuild.
"""
from __future__ import annotations

import logging
import sqlite3

log = logging.getLogger("optiflow.migrate")

# (table, column, sqlite type, default) — additive only, order-stable.
ADDITIVE_COLUMNS: list[tuple[str, str, str, str]] = [
    # phase 4 — employee master & payroll
    ("staff", "emp_no", "VARCHAR(30)", "''"),
    ("staff", "national_id", "VARCHAR(40)", "''"),
    ("staff", "designation", "VARCHAR(80)", "''"),
    ("staff", "joined_on", "DATETIME", "NULL"),
    ("staff", "iban", "VARCHAR(40)", "''"),
    ("staff", "bank", "VARCHAR(80)", "''"),
    ("staff", "basic_salary", "FLOAT", "0"),
    ("staff", "housing_allow", "FLOAT", "0"),
    ("staff", "transport_allow", "FLOAT", "0"),
    ("staff", "other_allow", "FLOAT", "0"),
    ("staff", "gosi_rate", "FLOAT", "0.0975"),
    ("staff", "advance_balance", "FLOAT", "0"),
    # phase 4 — configurable taxation
    ("products", "tax_rate_id", "INTEGER", "NULL"),
    # phase 4 — input VAT on supplier invoices
    ("grns", "vat_amount", "FLOAT", "0"),
    # phase 5 — sales attribution, purchase commission, freelancers
    ("sales", "seller_id", "INTEGER", "NULL"),
    ("sales", "freelancer_id", "INTEGER", "NULL"),
    ("grns", "purchaser_id", "INTEGER", "NULL"),
    ("commissions", "payee_type", "VARCHAR(12)", "'staff'"),
    ("commissions", "kind", "VARCHAR(12)", "'sale'"),
    ("commissions", "paid", "INTEGER", "0"),
    ("commissions", "note", "VARCHAR(160)", "''"),
    # phase 7 — forced first-login password change
    ("users", "must_change_password", "INTEGER", "0"),
    ("customers", "referred_by", "INTEGER", "NULL"),
    # the shop a customer was added in (accounts tied to one shop)
    ("customers", "shop_id", "INTEGER", "NULL"),
    # phase 7 — asset register upgrades
    ("assets", "asset_type_id", "INTEGER", "NULL"),
    ("assets", "assigned_to", "VARCHAR(120)", "''"),
    # phase 8 — purchase invoices link payables to the supplier invoice
    ("payables", "invoice_id", "INTEGER", "NULL"),
    # phase 8 — sales orders link invoices; advances track refunds
    ("sales", "order_id", "INTEGER", "NULL"),
    ("customer_advances", "refunded", "FLOAT", "0"),
    ("quotations", "order_id", "INTEGER", "NULL"),
    # phase 8 — Rx values captured per invoice/quotation line
    ("sale_lines", "rx_eye", "VARCHAR(4)", "''"),
    ("sale_lines", "rx_sph", "FLOAT", "NULL"),
    ("sale_lines", "rx_cyl", "FLOAT", "NULL"),
    ("sale_lines", "rx_axis", "FLOAT", "NULL"),
    ("sale_lines", "rx_add", "FLOAT", "NULL"),
    ("sale_lines", "rx_dia", "FLOAT", "NULL"),
    ("sale_lines", "rx_bc", "FLOAT", "NULL"),
    ("quotation_lines", "rx_eye", "VARCHAR(4)", "''"),
    ("quotation_lines", "rx_sph", "FLOAT", "NULL"),
    ("quotation_lines", "rx_cyl", "FLOAT", "NULL"),
    ("quotation_lines", "rx_axis", "FLOAT", "NULL"),
    ("quotation_lines", "rx_add", "FLOAT", "NULL"),
    ("quotation_lines", "rx_dia", "FLOAT", "NULL"),
    ("quotation_lines", "rx_bc", "FLOAT", "NULL"),
    # advances may be scoped to a sales order (applied first on delivery)
    ("customer_advances", "order_id", "INTEGER", "NULL"),
    # phase 9 — richer purchase invoices (paper-invoice fields, image 1/2)
    ("purchase_invoices", "purchase_mode", "VARCHAR(12)", "'credit'"),
    ("purchase_invoice_lines", "particulars", "VARCHAR(200)", "''"),
    ("purchase_invoice_lines", "brand", "VARCHAR(60)", "''"),
    ("purchase_invoice_lines", "model", "VARCHAR(60)", "''"),
    ("purchase_invoice_lines", "colour", "VARCHAR(40)", "''"),
    ("purchase_invoice_lines", "size", "VARCHAR(20)", "''"),
    ("purchase_invoice_lines", "barcode", "VARCHAR(40)", "''"),
    ("purchase_invoice_lines", "sales_rate", "FLOAT", "0"),
    ("purchase_invoice_lines", "rx_eye", "VARCHAR(4)", "''"),
    ("purchase_invoice_lines", "rx_sph", "FLOAT", "NULL"),
    ("purchase_invoice_lines", "rx_cyl", "FLOAT", "NULL"),
    ("purchase_invoice_lines", "rx_axis", "FLOAT", "NULL"),
    ("purchase_invoice_lines", "rx_add", "FLOAT", "NULL"),
    # phase 9 — product master carries model/colour/size
    ("products", "model", "VARCHAR(60)", "''"),
    ("products", "colour", "VARCHAR(40)", "''"),
    ("products", "size", "VARCHAR(20)", "''"),
    # phase 10 — sales order lines carry the same optical/paper fields
    ("sales_order_lines", "brand", "VARCHAR(60)", "''"),
    ("sales_order_lines", "model", "VARCHAR(60)", "''"),
    ("sales_order_lines", "colour", "VARCHAR(40)", "''"),
    ("sales_order_lines", "size", "VARCHAR(20)", "''"),
    ("sales_order_lines", "barcode", "VARCHAR(40)", "''"),
    ("sales_order_lines", "hsn_code", "VARCHAR(12)", "''"),
    ("sales_order_lines", "rx_eye", "VARCHAR(4)", "''"),
    ("sales_order_lines", "rx_sph", "FLOAT", "NULL"),
    ("sales_order_lines", "rx_cyl", "FLOAT", "NULL"),
    ("sales_order_lines", "rx_axis", "FLOAT", "NULL"),
    ("sales_order_lines", "rx_add", "FLOAT", "NULL"),
    # phase 10c — back-to-back procurement (SO → multiple POs)
    ("po_lines", "details", "TEXT", "''"),
    ("po_lines", "source_so_line_id", "INTEGER", "NULL"),
    # phase 10b — separate doctor / optometrist on eye exams
    ("eye_exams", "optometrist_id", "INTEGER", "NULL"),
    # phase 11 — audit actor attribution
    ("change_log", "user_id", "INTEGER", "NULL"),
    ("change_log", "username", "VARCHAR(60)", "''"),
    # phase 12 — customer place (town); `state` stays for the GST split
    ("customers", "place", "VARCHAR(80)", "''"),
    # sales orders carry the prescription; lab jobs know their order
    ("sales_orders", "prescription_id", "INTEGER", "NULL"),
    ("lab_jobs", "order_id", "INTEGER", "NULL"),
    # head office, patients on an account
    ("shops", "is_head_office", "BOOLEAN", "0"),
    ("shops", "own_computer", "BOOLEAN", "0"),
    ("sales_orders", "patient_id", "INTEGER", "NULL"),
    ("prescriptions", "patient_id", "INTEGER", "NULL"),
    # a stock request the head office ordered from a supplier
    ("stock_requests", "po_id", "INTEGER", "NULL"),
    # sales order grid: discount percent, PD, "order from head office" flag
    ("sales_order_lines", "rx_pd", "VARCHAR(12)", "''"),
    ("sales_order_lines", "disc_pct", "FLOAT", "0"),
    ("sales_order_lines", "special_details", "TEXT", "''"),
    ("sales_order_lines", "force_order", "BOOLEAN", "0"),
    # back orders become a draft PO at head office; shop sees date + tracking
    ("purchase_orders", "sales_order_id", "INTEGER", "NULL"),
    ("purchase_orders", "tracking_no", "VARCHAR(80)", "''"),
    ("purchase_orders", "sent_at", "DATETIME", "NULL"),
    ("customer_advances", "method", "VARCHAR(20)", "''"),
    # patient visits: MRD and prescription numbers, whose exam it was
    ("patients", "mrd_no", "VARCHAR(30)", "''"),
    ("prescriptions", "number", "VARCHAR(30)", "''"),
    ("prescriptions", "exam_id", "INTEGER", "NULL"),
    ("eye_exams", "patient_id", "INTEGER", "NULL"),
    # order numbers that start with the shop
    ("shops", "order_prefix", "VARCHAR(6)", "''"),
    # tax and HSN per category, HSN as billed
    ("categories", "kind", "VARCHAR(20)", "''"),
    ("categories", "hsn_code", "VARCHAR(12)", "''"),
    ("categories", "tax_rate_id", "INTEGER", "NULL"),
    ("categories", "has_power", "BOOLEAN", "0"),
    ("categories", "sort", "INTEGER", "100"),
    ("tax_settings", "hsn_digits", "INTEGER", "4"),
    ("sale_lines", "hsn_code", "VARCHAR(12)", "''"),
    # 0: lines saved before the price became the MRP keep GST on top
    ("sale_lines", "incl_tax", "BOOLEAN", "0"),
    ("sales_order_lines", "incl_tax", "BOOLEAN", "0"),
    ("quotation_lines", "incl_tax", "BOOLEAN", "0"),
    # salesman, lens consultant, discount limits
    ("approval_requests", "ref", "VARCHAR(64)", "''"),
    ("sales", "consultant_id", "INTEGER", "NULL"),
    ("sales_orders", "seller_id", "INTEGER", "NULL"),
    ("sales_orders", "consultant_id", "INTEGER", "NULL"),
    ("sales_orders", "disc_state", "VARCHAR(12)", "''"),
    ("sales_orders", "disc_ok_pct", "FLOAT", "0"),
    ("sales_orders", "lab_wait", "VARCHAR(80)", "''"),
    # the reference number head office gives a shop
    ("stock_requests", "ref_no", "VARCHAR(30)", "''"),
    ("purchase_orders", "ref_no", "VARCHAR(30)", "''"),
    # head office warehouse, quality checks, remakes and cancellations
    ("sales_orders", "workflow_stage", "VARCHAR(24)", "'draft'"),
    ("sales_orders", "is_customer_own_frame", "BOOLEAN", "0"),
    ("sales_orders", "cof_details", "VARCHAR(300)", "''"),
    ("sales_orders", "parent_order_id", "INTEGER", "NULL"),
    ("sales_orders", "remake_type", "VARCHAR(20)", "''"),
    ("sales_orders", "remake_reason", "VARCHAR(200)", "''"),
    ("sales_orders", "cancel_state", "VARCHAR(12)", "''"),
    ("sales_orders", "cancel_reason", "VARCHAR(300)", "''"),
    ("sales_orders", "cut_lens_fee", "FLOAT", "0"),
    ("sales_orders", "seller_name", "VARCHAR(80)", "''"),
    ("sales_orders", "billed_by", "VARCHAR(80)", "''"),
    ("sales_orders", "remarks", "VARCHAR(500)", "''"),
    ("lab_jobs", "remake_count", "INTEGER", "0"),
    ("lab_jobs", "lab_shop_id", "INTEGER", "NULL"),
    ("po_lines", "request_line_id", "INTEGER", "NULL"),
    ("transfers", "order_id", "INTEGER", "NULL"),
    ("visits", "recheck_order_id", "INTEGER", "NULL"),
    # the doctor's prescription on an eye test
    ("prescriptions", "doctor_id", "INTEGER", "NULL"),
    ("prescriptions", "diagnosis", "VARCHAR(300)", "''"),
    ("prescriptions", "advice", "TEXT", "''"),
    ("prescriptions", "prescribed_at", "DATETIME", "NULL"),
    # shop-numbered barcodes
    ("shops", "barcode_no", "VARCHAR(2)", "''"),
    ("products", "item_no", "VARCHAR(6)", "''"),
    # stock head office sells to the shops, at each shop's rate
    ("shops", "supply_rate", "FLOAT", "0"),
    ("transfers", "rate_pct", "FLOAT", "NULL"),
    ("transfer_lines", "unit_price", "FLOAT", "NULL"),
    ("transfer_lines", "credited_qty", "FLOAT", "0"),
    # Verify Stock: a count of one rack
    ("stock_counts", "rack", "VARCHAR(20)", "''"),
    ("stock_counts", "posted_at", "DATETIME", "NULL"),
    ("stock_counts", "posted_by", "INTEGER", "NULL"),
    ("purchase_rack_counts", "count_date", "DATETIME", "NULL"),
    # one barcode per item per purchase order
    ("products", "lot_of_id", "INTEGER", "NULL"),
    ("products", "lot_po_id", "INTEGER", "NULL"),
    # the customer app
    ("products", "in_app", "BOOLEAN", "1"),
    ("sales_orders", "app_account_id", "INTEGER", "NULL"),
    ("sales_orders", "app_confirmed_at", "DATETIME", "NULL"),
    ("appointments", "app_account_id", "INTEGER", "NULL"),
]

# one number, one patient: the database itself refuses a second one
UNIQUE_INDEXES = [
    ("patients", "mrd_no", "ux_patients_mrd_no"),
    ("prescriptions", "number", "ux_prescriptions_number"),
    # a barcode must name one shop and one product
    ("shops", "barcode_no", "ux_shops_barcode_no"),
    ("products", "item_no", "ux_products_item_no"),
]


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def run(engine) -> None:
    """Apply pending additive column migrations on the given engine."""
    raw = engine.raw_connection()
    try:
        con = raw.cursor if hasattr(raw, "cursor") else raw
        # sqlite3 DBAPI connection vs SQLAlchemy raw connection proxy
        conn = raw.connection if hasattr(raw, "connection") else raw
        cur = conn.cursor()
        changed = 0
        for table, column, ctype, default in ADDITIVE_COLUMNS:
            existing = {row[1] for row in cur.execute(f"PRAGMA table_info({table})").fetchall()}
            if not existing:
                continue  # table not created yet; create_all handles it
            if column in existing:
                continue
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ctype} DEFAULT {default}")
            changed += 1
        if changed:
            conn.commit()
            log.info("schema migration: added %d column(s)", changed)
        for table, column, name in UNIQUE_INDEXES:
            if column in {row[1] for row in cur.execute(f"PRAGMA table_info({table})").fetchall()}:
                cur.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table}({column}) WHERE {column} <> ''")
        conn.commit()
    finally:
        raw.close()
