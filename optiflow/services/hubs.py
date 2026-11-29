"""Section-hub intelligence: process flows, KPIs and action panels per section.

Each sidebar group has an overview "hub" page (/hub/<slug>). This module gives
every hub its process flow (the natural order of pages in the section), a few
live KPIs, and smart panels that point the user at what needs attention —
out-of-stock items, unpaid supplier bills, part-paid orders, payslips not yet
prepared, today's appointments, and so on.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (Appointment, CustomerAdvance, EyeExam, GRN, LabJob,
                      Payable, PayrollRun, Product, PurchaseInvoice,
                      PurchaseOrder, SalesOrder, ServiceTicket, Sale, Supplier)


# ---------------------------------------------------------------- flows
# "Main functions" tiles per section hub. `seq: True` marks steps that form
# a true sequence — an arrow is drawn only between two consecutive seq steps.
# `tip` is the hover callout (what the step does / what it produces).
FLOWS: dict[str, list[dict]] = {
    "operations": [
        {"label": "Dashboard", "path": "/dashboard", "hint": "Today at a glance",
         "tip": "Live sales, orders and alerts for today — your starting point each morning."},
        {"label": "Point of Sale", "path": "/pos", "hint": "Sell and take payment",
         "tip": "Ring up a sale, take cash/card/credit, print the tax invoice and open the cash drawer."},
        {"label": "Sales Orders", "path": "/orders", "hint": "Order with advance payment",
         "tip": "Take an order with an advance, then deliver and invoice when stock arrives."},
        {"label": "Quotations", "path": "/quotations", "hint": "Estimates to convert",
         "tip": "Prepare price estimates; convert an accepted quote into a sales order in one click."},
        {"label": "Sales History", "path": "/sales", "hint": "Search and reprint",
         "tip": "Find any past sale, reprint its invoice, or take a return against it."},
    ],
    "stock": [
        {"label": "Purchase Order", "path": "/purchasing/new", "hint": "Order from supplier", "seq": True,
         "tip": "Raise an order on a supplier at agreed costs. Produces the PO you receipt against."},
        {"label": "Goods Receipt (GRN)", "path": "/purchasing/grns", "hint": "Stock in, at cost", "seq": True,
         "tip": "Receive what arrived: stock in, moving-average cost updated, input VAT and payable booked."},
        {"label": "Purchase Invoice", "path": "/purchasing/invoices", "hint": "Book the supplier bill", "seq": True,
         "tip": "Match the supplier's paper bill to the receipt, book discounts/charges, print and export."},
        {"label": "Stock Levels", "path": "/inventory", "hint": "Live on-hand per shop",
         "tip": "What is on hand at each shop right now, valued at moving-average cost."},
        {"label": "Date-wise Stock Report", "path": "/reports/stock", "hint": "Opening → closing",
         "tip": "For any date range: opening, purchases, sales, transfers and closing quantity/value."},
        {"label": "Reorder Suggestions", "path": "/reorder", "hint": "What to buy next",
         "tip": "Items at or below minimum level, with suggested order quantities."},
    ],
    "crm": [
        {"label": "New Customer", "path": "/customers/new", "hint": "Register the customer", "seq": True,
         "tip": "Capture the customer's details, loyalty enrolment and communication preferences."},
        {"label": "Appointment", "path": "/appointments", "hint": "Book the eye exam", "seq": True,
         "tip": "Slot the customer into a doctor's diary; reminders go out automatically."},
        {"label": "Eye Exam", "path": "/exams/new", "hint": "Record the prescription", "seq": True,
         "tip": "Record the Rx (SPH/CYL/AXIS/ADD) — it flows straight into POS and lab jobs."},
        {"label": "POS / Sales Order", "path": "/pos", "hint": "Sell against the Rx", "seq": True,
         "tip": "Sell frames/lenses against the recorded prescription, with the Rx printed on the invoice."},
        {"label": "Recalls", "path": "/crm/recalls", "hint": "Bring customers back",
         "tip": "Due follow-ups: new-glass checkups, contact-lens refits, warranty reminders."},
    ],
    "service": [
        {"label": "Service Ticket", "path": "/service/tickets", "hint": "Log the repair", "seq": True,
         "tip": "Log a repair/adjustment with promise date and status the customer can be told."},
        {"label": "Lab Job", "path": "/lab/jobs", "hint": "Fit / surfacing work", "seq": True,
         "tip": "Send fitting or surfacing work to the lab and track it until dispensed."},
        {"label": "Warranty", "path": "/warranty", "hint": "Coverage claims",
         "tip": "Manufacturer warranty claims on frames and lenses sold."},
        {"label": "Insurance", "path": "/insurance", "hint": "Claims pipeline",
         "tip": "Insurer claims: submission, approval and settlement tracking."},
    ],
    "finance": [
        {"label": "Day Book / Cash Book", "path": "/accounting/cash-book", "hint": "Money in / out",
         "tip": "Every receipt and payment by day — reconcile it to the bank statement."},
        {"label": "Receivables", "path": "/accounting/receivables", "hint": "Collect from customers",
         "tip": "Credit sales outstanding, with ageing — record settlements as cash arrives."},
        {"label": "Payables", "path": "/accounting/payables", "hint": "Pay supplier bills",
         "tip": "Supplier bills open for payment, with due dates — settle and print payment advice."},
        {"label": "Vouchers / Journals", "path": "/vouchers", "hint": "Non-trade entries",
         "tip": "Post expenses, accruals and corrections that don't flow through trade documents."},
        {"label": "Trial Balance → P&L", "path": "/accounting/trial-balance", "hint": "Prove the ledger",
         "tip": "Debits vs credits by account; drill into the P&L from here."},
        {"label": "Balance Sheet", "path": "/accounting/balance-sheet", "hint": "Position",
         "tip": "What the business owns and owes at a date — assets, liabilities, capital."},
    ],
    "assets": [
        {"label": "Asset Register", "path": "/assets", "hint": "Depreciating assets",
         "tip": "Fixed assets with cost, accumulated depreciation and net book value."},
        {"label": "Calibration & AMC", "path": "/calibrations", "hint": "Equipment upkeep",
         "tip": "Scheduled calibration and maintenance contracts for optometry equipment."},
        {"label": "Payroll", "path": "/payroll", "hint": "Monthly salary run",
         "tip": "Prepare, approve and post the monthly payroll with GOSI and deductions."},
    ],
    "insights": [
        {"label": "Management Reports", "path": "/reports", "hint": "Sales / margin rollup",
         "tip": "Sales, margin and productivity rollups across shops and periods."},
        {"label": "Stock Report (Date Wise)", "path": "/reports/stock", "hint": "Movement + closing value",
         "tip": "Stock movement and valuation for any period, per shop or consolidated."},
        {"label": "Margins by Brand", "path": "/reports/brands", "hint": "Where profit sits",
         "tip": "Gross margin by brand and category — spot what to push and what to drop."},
        {"label": "Ad-hoc Builder", "path": "/reports/builder", "hint": "Group & pivot any table",
         "tip": "Build your own view: pick a dataset, group it, pivot it, export it."},
    ],
    "governance": [
        {"label": "Approvals", "path": "/approvals", "hint": "Pending requests",
         "tip": "Discounts, refunds and write-offs waiting for a manager's approval."},
        {"label": "Tasks", "path": "/tasks", "hint": "Follow-ups",
         "tip": "Assigned follow-ups with due dates and completion status."},
        {"label": "Compliance", "path": "/compliance", "hint": "Licences & renewals",
         "tip": "Trade licences, permits and renewals with expiry alerts."},
    ],
    "system": [
        {"label": "Sync Console", "path": "/sync", "hint": "Shop ↔ HQ merge",
         "tip": "Send/receive transaction packets between shops and HQ; review and merge."},
        {"label": "Products & Prices", "path": "/products", "hint": "Catalogue",
         "tip": "Product master: SKUs, categories, costs, selling prices and tax rates."},
        {"label": "Users", "path": "/users", "hint": "Access control",
         "tip": "User accounts, roles and page-level permissions."},
        {"label": "User Guide", "path": "/help", "hint": "Concepts & examples",
         "tip": "How the pieces fit together, with worked examples."},
    ],
}

# sections an accountant-like role never sees people numbers for
_MONEY_KEYS = {"finance", "insights"}


def _r2(v) -> float:
    return round(float(v or 0.0), 2)


def intel(db: Session, key: str) -> dict:
    """Live data for the hub page: kpis (label, value, sub) and panels
    (title, note, rows[(label, value, href)]). Any query failure is
    swallowed — a hub should still render."""
    try:
        return _INTEL.get(key, _empty)(db)
    except Exception:
        return _empty(db)


def _empty(db: Session) -> dict:
    return {"kpis": [], "panels": []}


def _ops_intel(db: Session) -> dict:
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    sales_today = db.execute(
        select(func.count(Sale.id), func.coalesce(func.sum(Sale.total), 0))
        .where(Sale.created_at >= today, Sale.ref_sale_id == None)).one()  # noqa: E711
    open_orders = db.execute(
        select(func.count(SalesOrder.id)).where(
            SalesOrder.status.in_(["open", "partial"]))).scalar() or 0
    # part-paid orders: advances outstanding against open orders
    part_paid = 0
    for adv in db.execute(select(CustomerAdvance)).scalars():
        if adv.order_id and (adv.amount - adv.applied - adv.refunded) > 0.009:
            part_paid += 1
    return {"kpis": [
        {"label": "Sales today", "value": str(sales_today[0]),
         "sub": f"{sales_today[1]:,.2f} collected", "href": "/sales"},
        {"label": "Open orders", "value": str(open_orders),
         "sub": "to deliver & invoice", "href": "/orders"},
        {"label": "Part-paid orders", "value": str(part_paid),
         "sub": "advances held against orders", "href": "/orders"},
    ], "panels": [
        {"title": "Waiting on delivery", "note": "Open sales orders — deliver to raise the tax invoice.",
         "rows": [[o.number, f"{o.total:,.2f}", f"/orders/{o.id}"] for o in db.execute(
             select(SalesOrder).where(SalesOrder.status.in_(["open", "partial"]))
             .order_by(SalesOrder.id.desc()).limit(6)).scalars()],
         "path": "/orders"},
    ]}


def _stock_intel(db: Session) -> dict:
    from .common import stock_map
    products = db.execute(select(Product).where(Product.active == True)).scalars().all()  # noqa: E712
    total_by_prod = {pid: round(qty, 2)
                     for pid, qty in stock_map(db).items()}
    out_of_stock = [p for p in products if total_by_prod.get(p.id, 0.0) <= 0][:8]
    negative = [p for p in products if total_by_prod.get(p.id, 0.0) < 0][:8]
    open_pos = db.execute(
        select(func.count(PurchaseOrder.id)).where(
            PurchaseOrder.status.in_(["draft", "submitted", "partial"]))).scalar() or 0
    grn_wo_inv = 0
    grn_ids = [g.id for g in db.execute(
        select(GRN).order_by(GRN.id.desc()).limit(40)).scalars()]
    if grn_ids:
        invoiced_grns = set(db.execute(
            select(PurchaseInvoice.grn_id).where(
                PurchaseInvoice.grn_id.in_(grn_ids))).scalars())
        grn_wo_inv = len([g for g in grn_ids if g not in invoiced_grns])
    unpaid = db.execute(
        select(func.count(Payable.id)).where(Payable.status != "paid")).scalar() or 0
    # PO-level detail for the panels: which POs still await goods, which
    # GRNs still need the supplier's bill
    awaiting_receipt = db.execute(
        select(PurchaseOrder).where(
            PurchaseOrder.status.in_(["submitted", "partial"]))
        .order_by(PurchaseOrder.id.desc()).limit(6)).scalars().all()
    await_rows = []
    for po in awaiting_receipt:
        s = db.get(Supplier, po.supplier_id)
        await_rows.append([po.number + " — " + (s.name if s else "?"), po.status,
                           f"/purchasing/{po.id}"])
    unbilled = []
    if grn_ids:
        for g in db.execute(select(GRN).where(GRN.id.in_(grn_ids))
                            .order_by(GRN.id.desc())).scalars():
            if g.id not in invoiced_grns:
                s = db.get(Supplier, g.supplier_id)
                unbilled.append([g.number + " — " + (s.name if s else "?"),
                                 round(g.total, 2),
                                 f"/purchasing/invoices/new?grn_id={g.id}"])
        unbilled = unbilled[:6]
    return {"kpis": [
        {"label": "Open POs", "value": str(open_pos), "sub": "awaiting receipt",
         "href": "/purchasing"},
        {"label": "GRNs w/o bill", "value": str(grn_wo_inv), "sub": "invoice to book",
         "href": "/purchasing/invoices/new"},
        {"label": "Unpaid bills", "value": str(unpaid), "sub": "AP open items",
         "href": "/accounting/payables"},
        {"label": "Out of stock", "value": str(len(out_of_stock)), "sub": "reorder now",
         "href": "/reorder"},
    ], "panels": [
        {"title": "POs awaiting receipt", "note": "Chase the supplier or receive what has arrived.",
         "rows": await_rows, "path": "/purchasing"},
        {"title": "Received not billed", "note": "GRNs without a supplier invoice — bill them to book the payable.",
         "rows": unbilled, "path": "/purchasing/invoices/new"},
        {"title": "Out of stock", "note": "Nothing on hand — reorder or transfer in.",
         "rows": [[p.sku + " — " + p.name, f"min {p.min_level:g}", "/reorder"] for p in out_of_stock],
         "path": "/reorder"},
        {"title": "Minus stock (check!)", "note": "Sold more than received — missing GRN?",
         "rows": [[p.sku + " — " + p.name, "negative", "/reports/stock?filter=minus"] for p in negative],
         "path": "/reports/stock?filter=minus"},
    ]}


def _crm_intel(db: Session) -> dict:
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = today + timedelta(days=1)
    appts_today = db.execute(
        select(func.count(Appointment.id)).where(
            Appointment.slot >= today, Appointment.slot < tomorrow,
            Appointment.status == "booked")).scalar() or 0
    exams_month = db.execute(
        select(func.count(EyeExam.id)).where(EyeExam.created_at >= today.replace(day=1))).scalar() or 0
    pending_lab = db.execute(
        select(func.count(LabJob.id)).where(LabJob.status != "done")).scalar() or 0
    open_tickets = db.execute(
        select(func.count(ServiceTicket.id)).where(ServiceTicket.status != "closed")).scalar() or 0
    return {"kpis": [
        {"label": "Appointments today", "value": str(appts_today), "sub": "booked",
         "href": "/appointments"},
        {"label": "Exams this month", "value": str(exams_month), "sub": "converted to Rx",
         "href": "/exams"},
        {"label": "Lab jobs open", "value": str(pending_lab), "sub": "in workshop",
         "href": "/lab/jobs"},
        {"label": "Service tickets open", "value": str(open_tickets), "sub": "after-sales",
         "href": "/service/tickets"},
    ], "panels": [
        {"title": "Today's diary", "note": "Booked appointments — confirm and prepare the exam room.",
         "rows": [[f"{a.slot.strftime('%H:%M')}", getattr(a, 'purpose', 'exam'), "/appointments/day"] for a in db.execute(
             select(Appointment).where(Appointment.slot >= today, Appointment.slot < tomorrow,
                                       Appointment.status == "booked")
             .order_by(Appointment.slot).limit(6)).scalars()],
         "path": "/appointments/day"},
    ]}


def _finance_intel(db: Session) -> dict:
    ap_open = db.execute(
        select(func.coalesce(func.sum(Payable.amount - Payable.paid), 0))
        .where(Payable.status != "paid")).scalar() or 0
    overdue = db.execute(
        select(func.count(Payable.id)).where(Payable.status != "paid",
                                             Payable.due_date < datetime.utcnow())).scalar() or 0
    month = datetime.utcnow().strftime("%Y-%m")
    payroll_done = db.execute(
        select(func.count(PayrollRun.id)).where(PayrollRun.month == month,
                                                PayrollRun.status == "posted")).scalar() or 0
    return {"kpis": [
        {"label": "AP open", "value": f"{ap_open:,.0f}", "sub": "supplier balances",
         "href": "/accounting/payables"},
        {"label": "Overdue bills", "value": str(overdue), "sub": "past due date",
         "href": "/accounting/payables"},
        {"label": "Payroll this month", "value": "done" if payroll_done else "pending",
         "sub": month, "href": "/payroll"},
    ], "panels": [
        {"title": "Bills to pay", "note": "Oldest open supplier bills first.",
         "rows": [[p.number or f"#{p.id}", f"{p.amount - p.paid:,.2f}",
                   f"/purchasing/invoices/{p.invoice_id}" if p.invoice_id
                   else "/accounting/payables"] for p in db.execute(
             select(Payable).where(Payable.status != "paid")
             .order_by(Payable.due_date).limit(6)).scalars()],
         "path": "/accounting/payables"},
    ]}


_INTEL = {
    "operations": _ops_intel,
    "stock": _stock_intel,
    "crm": _crm_intel,
    "finance": _finance_intel,
    "assets": _finance_intel,   # payroll + assets share the HR/paying view
    "service": _crm_intel,      # tickets/lab overlap the clinic pipeline
}
