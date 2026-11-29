"""Template context helpers: nav + sidebar, rendered per role."""
import json

NAV_ITEMS = [
    {"path": "/dashboard", "label": "Dashboard"},
    {"path": "/pos", "label": "POS"},
    {"path": "/inventory", "label": "Inventory"},
    {"path": "/purchasing", "label": "Purchasing"},
    {"path": "/customers", "label": "Customers"},
    {"path": "/accounting", "label": "Accounting"},
    {"path": "/expenses", "label": "Expenses"},
    {"path": "/assets", "label": "Assets"},
    {"path": "/staff", "label": "Staff"},
    {"path": "/freelancers", "label": "Freelancers"},
    {"path": "/shops", "label": "Shops"},
    {"path": "/reports", "label": "Reports"},
    {"path": "/sync", "label": "Sync"},
    {"path": "/help", "label": "? Help"},
]

SIDEBAR = {
    "admin": [
        {"title": "Operations", "subs": [
            {"title": "Overview", "items": [
                {"path": "/dashboard", "label": "Dashboard"},
            ]},
            {"title": "Selling", "items": [
                {"path": "/pos", "label": "Point of Sale"},
                {"path": "/sales", "label": "Sales History"},
                {"path": "/orders", "label": "Sales Orders"},
                {"path": "/quotations", "label": "Quotations"},
                {"path": "/credit-notes", "label": "Credit Notes / Returns"},
                {"path": "/advances", "label": "Customer Advances"},
            ]},
        ]},
        {"title": "Stock & Purchasing", "subs": [
            {"title": "Inventory", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/inventory/movements", "label": "Stock Movements"},
                {"path": "/inventory/serials", "label": "Serial Items"},
                {"path": "/inventory/adjust", "label": "Stock Adjustment"},
                {"path": "/inventory/damages", "label": "Damage Register"},
                {"path": "/counts", "label": "Stock Counts"},
                {"path": "/reorder", "label": "Reorder Suggestions"},
            ]},
            {"title": "Supply Chain", "items": [
                {"path": "/purchasing", "label": "Purchase Orders"},
                {"path": "/purchasing/new", "label": "New Purchase Order"},
                {"path": "/purchasing/grns", "label": "Goods Receipts"},
                {"path": "/purchasing/invoices", "label": "Purchase Invoices"},
                {"path": "/backorders", "label": "Backorders"},
                {"path": "/suppliers", "label": "Suppliers"},
                {"path": "/procurement", "label": "Procurement Intelligence"},
                {"path": "/transfers", "label": "Transfers"},
            ]},
        ]},
        {"title": "CRM & Clinic", "subs": [
            {"title": "Customers", "items": [
                {"path": "/customers", "label": "Customers"},
                {"path": "/customers/new", "label": "New Customer"},
                {"path": "/customers-duplicates", "label": "Duplicate Customers"},
                {"path": "/crm/recalls", "label": "Recall Due List"},
            ]},
            {"title": "Clinic", "items": [
                {"path": "/clinic/quick", "label": "Clinical Quick Console"},
                {"path": "/exams", "label": "Eye Exams"},
                {"path": "/exams/new", "label": "New Exam"},
                {"path": "/appointments", "label": "Appointments"},
                {"path": "/appointments/day", "label": "Appointment Diary"},
                {"path": "/doctors", "label": "Doctors"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
            ]},
            {"title": "Engagement", "items": [
                {"path": "/referrals", "label": "Referrals"},
                {"path": "/birthdays", "label": "Birthdays"},
                {"path": "/messages", "label": "Messages"},
                {"path": "/feedback", "label": "Feedback"},
            ]},
        ]},
        {"title": "Service & Insurance", "subs": [
            {"title": "After-sales", "items": [
                {"path": "/service/tickets", "label": "Service Tickets"},
                {"path": "/lab/jobs", "label": "Lab Jobs"},
                {"path": "/warranty", "label": "Warranties"},
                {"path": "/calibrations", "label": "Calibration & AMC"},
            ]},
            {"title": "Insurance", "items": [
                {"path": "/insurance", "label": "Insurance Claims"},
            ]},
        ]},
        {"title": "Finance & Accounting", "subs": [
            {"title": "General Ledger", "items": [
                {"path": "/accounting", "label": "General Ledger"},
                {"path": "/accounting/journal", "label": "Manual Journal"},
                {"path": "/accounting/journal/import", "label": "Import Journals (CSV)"},
                {"path": "/vouchers", "label": "Vouchers"},
                {"path": "/recurring", "label": "Recurring Journals"},
                {"path": "/recon", "label": "Bank Reconciliation"},
                {"path": "/coa", "label": "Chart of Accounts"},
                {"path": "/coa/import", "label": "Import Accounts (CSV)"},
            ]},
            {"title": "Receivables & Payables", "items": [
                {"path": "/accounting/receivables", "label": "Receivables (AR)"},
                {"path": "/accounting/payables", "label": "Payables (AP)"},
                {"path": "/expenses", "label": "Expenses & Petty Cash"},
                {"path": "/petty", "label": "Petty Cash Floats"},
            ]},
            {"title": "Statements", "items": [
                {"path": "/accounting/trial-balance", "label": "Trial Balance"},
                {"path": "/accounting/pnl", "label": "Profit & Loss"},
                {"path": "/accounting/balance-sheet", "label": "Balance Sheet"},
                {"path": "/accounting/day-book", "label": "Day Book"},
                {"path": "/accounting/cash-book", "label": "Cash Book"},
                {"path": "/accounting/ageing", "label": "AR/AP Ageing"},
            ]},
            {"title": "Costing & Budgets", "items": [
                {"path": "/accounting/costing", "label": "Cost Control"},
                {"path": "/accounting/cost-centers", "label": "Cost Centers"},
                {"path": "/accounting/budgets", "label": "Budgets"},
            ]},
            {"title": "Tax", "items": [
                {"path": "/taxes", "label": "Taxes & GST"},
                {"path": "/tax-settings", "label": "Tax Settings (GST)"},
                {"path": "/gst", "label": "GST Summary (GSTR-1)"},
            ]},
        ]},
        {"title": "Assets & People", "subs": [
            {"title": "Assets", "items": [
                {"path": "/assets", "label": "Asset Register"},
                {"path": "/asset-types", "label": "Asset Types"},
            ]},
            {"title": "HR", "items": [
                {"path": "/hr", "label": "HR Management"},
                {"path": "/staff", "label": "Staff, Commissions & Purchasers"},
                {"path": "/freelancers", "label": "Freelance Promoters"},
                {"path": "/payroll", "label": "Payroll"},
            ]},
            {"title": "Network", "items": [
                {"path": "/shops", "label": "Shops & Branches"},
                {"path": "/franchise", "label": "Franchise & Royalties"},
                {"path": "/corporate", "label": "Corporate Accounts"},
            ]},
        ]},
        {"title": "Insights & Growth", "subs": [
            {"title": "Analytics", "items": [
                {"path": "/funnel", "label": "Conversion Funnel"},
                {"path": "/reports", "label": "Management Reports"},
                {"path": "/reports/brands", "label": "Margins by Brand"},
                {"path": "/reports/productivity", "label": "Staff Productivity"},
                {"path": "/reports/budgets", "label": "Budget vs Actual"},
                {"path": "/reports/builder", "label": "Ad-hoc Report Builder"},
            ]},
            {"title": "Growth", "items": [
                {"path": "/camps", "label": "Eye Camps"},
                {"path": "/promotions", "label": "Promotions"},
                {"path": "/subscriptions", "label": "CL Subscriptions"},
                {"path": "/recommendations", "label": "AI Recommendations"},
                {"path": "/tryon", "label": "Photo Try-On"},
                {"path": "/try3d", "label": "3D Glasses Studio"},
            ]},
            {"title": "Training Data", "items": [
                {"path": "/reports/training", "label": "Training Data (Load & Reset)"},
            ]},
        ]},
        {"title": "Governance", "subs": [
            {"title": "Control", "items": [
                {"path": "/approvals", "label": "Approvals"},
                {"path": "/tasks", "label": "Tasks & Follow-ups"},
                {"path": "/compliance", "label": "Compliance Register"},
            ]},
        ]},
        {"title": "System", "subs": [
            {"title": "Administration", "items": [
                {"path": "/sync", "label": "Sync Console"},
                {"path": "/products", "label": "Products & Prices"},
                {"path": "/users", "label": "User Accounts"},
                {"path": "/settings", "label": "Settings & Company"},
                {"path": "/access", "label": "Role Access Matrix"},
                {"path": "/portability", "label": "Backup & Restore"},
                {"path": "/audit", "label": "Audit Trail"},
                {"path": "/help", "label": "User Guide"},
                {"path": "/help/training", "label": "Guided Training"},
            ]},
        ]},
    ],
    "manager": [
        {"title": "Operations", "subs": [
            {"title": "Overview", "items": [
                {"path": "/dashboard", "label": "Dashboard"},
                {"path": "/funnel", "label": "Conversion Funnel"},
            ]},
            {"title": "Selling", "items": [
                {"path": "/pos", "label": "Point of Sale"},
                {"path": "/sales", "label": "Sales History"},
                {"path": "/orders", "label": "Sales Orders"},
                {"path": "/quotations", "label": "Quotations"},
                {"path": "/tasks", "label": "Tasks & Follow-ups"},
            ]},
        ]},
        {"title": "Stock & Purchasing", "subs": [
            {"title": "Inventory", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/inventory/damages", "label": "Damage Register"},
                {"path": "/transfers", "label": "Transfers"},
                {"path": "/inventory/adjust", "label": "Stock Adjustment"},
            ]},
            {"title": "Supply Chain", "items": [
                {"path": "/purchasing", "label": "Purchase Orders"},
                {"path": "/purchasing/new", "label": "New Purchase Order"},
                {"path": "/purchasing/invoices", "label": "Purchase Invoices"},
                {"path": "/backorders", "label": "Backorders"},
            ]},
        ]},
        {"title": "CRM & Clinic", "subs": [
            {"title": "Customers", "items": [
                {"path": "/customers", "label": "Customers"},
                {"path": "/crm/recalls", "label": "Recall Due List"},
            ]},
            {"title": "Clinic", "items": [
                {"path": "/exams", "label": "Eye Exams"},
                {"path": "/exams/new", "label": "New Exam"},
                {"path": "/clinic/quick", "label": "Quick Reading Entry"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
                {"path": "/prescriptions/new", "label": "New Prescription"},
                {"path": "/appointments", "label": "Appointments"},
                {"path": "/appointments/day", "label": "Appointment Diary"},
            ]},
        ]},
        {"title": "Service & Insurance", "subs": [
            {"title": "After-sales", "items": [
                {"path": "/service/tickets", "label": "Service Tickets"},
                {"path": "/lab/jobs", "label": "Lab Jobs"},
                {"path": "/warranty", "label": "Warranties"},
            ]},
        ]},
        {"title": "People & Network", "subs": [
            {"title": "HR", "items": [
                {"path": "/staff", "label": "Staff & Commissions"},
                {"path": "/hr", "label": "HR Management"},
                {"path": "/freelancers", "label": "Freelance Promoters"},
            ]},
            {"title": "Network", "items": [
                {"path": "/shops", "label": "Shops & Branches"},
            ]},
        ]},
        {"title": "Insights & Growth", "subs": [
            {"title": "Analytics", "items": [
                {"path": "/reports", "label": "Management Reports"},
                {"path": "/reports/builder", "label": "Ad-hoc Report Builder"},
                {"path": "/gst", "label": "GST Summary (GSTR-1)"},
            ]},
            {"title": "Growth", "items": [
                {"path": "/corporate", "label": "Corporate Accounts"},
                {"path": "/camps", "label": "Eye Camps"},
                {"path": "/promotions", "label": "Promotions"},
                {"path": "/subscriptions", "label": "CL Subscriptions"},
                {"path": "/recommendations", "label": "AI Recommendations"},
                {"path": "/tryon", "label": "Photo Try-On"},
                {"path": "/try3d", "label": "3D Glasses Studio"},
            ]},
            {"title": "Training Data", "items": [
                {"path": "/reports/training", "label": "Training Data (Load & Reset)"},
            ]},
        ]},
    ],
    "accountant": [
        {"title": "Finance & Accounting", "subs": [
            {"title": "General Ledger", "items": [
                {"path": "/accounting", "label": "General Ledger"},
                {"path": "/accounting/financial-years", "label": "Financial Years"},
                {"path": "/accounting/journal/import", "label": "Import Journals (CSV)"},
                {"path": "/vouchers", "label": "Vouchers"},
                {"path": "/recurring", "label": "Recurring Journals"},
                {"path": "/recon", "label": "Bank Reconciliation"},
                {"path": "/coa", "label": "Chart of Accounts"},
                {"path": "/coa/import", "label": "Import Accounts (CSV)"},
            ]},
            {"title": "Receivables & Payables", "items": [
                {"path": "/accounting/receivables", "label": "Receivables (AR)"},
                {"path": "/accounting/payables", "label": "Payables (AP)"},
                {"path": "/expenses", "label": "Expenses & Petty Cash"},
            ]},
            {"title": "Statements", "items": [
                {"path": "/accounting/trial-balance", "label": "Trial Balance"},
                {"path": "/accounting/pnl", "label": "Profit & Loss"},
                {"path": "/accounting/balance-sheet", "label": "Balance Sheet"},
                {"path": "/accounting/day-book", "label": "Day Book"},
                {"path": "/accounting/cash-book", "label": "Cash Book"},
                {"path": "/accounting/ageing", "label": "AR/AP Ageing"},
            ]},
            {"title": "Costing & Budgets", "items": [
                {"path": "/accounting/costing", "label": "Cost Control"},
                {"path": "/accounting/cost-centers", "label": "Cost Centers"},
                {"path": "/accounting/budgets", "label": "Budgets"},
            ]},
            {"title": "Tax", "items": [
                {"path": "/taxes", "label": "Taxes & GST"},
                {"path": "/tax-settings", "label": "Tax Settings (GST)"},
                {"path": "/gst", "label": "GST Summary (GSTR-1)"},
            ]},
        ]},
        {"title": "Assets & People", "subs": [
            {"title": "Assets", "items": [
                {"path": "/assets", "label": "Asset Register"},
                {"path": "/asset-types", "label": "Asset Types"},
            ]},
            {"title": "HR", "items": [
                {"path": "/payroll", "label": "Payroll"},
            ]},
        ]},
        {"title": "Insights", "subs": [
            {"title": "Analytics", "items": [
                {"path": "/funnel", "label": "Conversion Funnel"},
                {"path": "/reports", "label": "Management Reports"},
                {"path": "/reports/builder", "label": "Ad-hoc Report Builder"},
            ]},
            {"title": "Control", "items": [
                {"path": "/credit-notes", "label": "Credit Notes / Returns"},
                {"path": "/advances", "label": "Customer Advances"},
                {"path": "/approvals", "label": "Approvals"},
            ]},
        ]},
    ],
    "technician": [
        {"title": "Clinic", "subs": [
            {"title": "Eye Care", "items": [
                {"path": "/clinic/quick", "label": "Quick Reading Entry"},
                {"path": "/exams", "label": "Eye Exams"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
                {"path": "/customers", "label": "Customers"},
            ]},
            {"title": "Overview", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/dashboard", "label": "Dashboard"},
            ]},
        ]},
    ],
    "optometrist": [
        {"title": "Clinic", "subs": [
            {"title": "Eye Care", "items": [
                {"path": "/clinic/quick", "label": "Quick Reading Entry"},
                {"path": "/exams", "label": "Eye Exams"},
                {"path": "/exams/new", "label": "New Exam"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
                {"path": "/prescriptions/new", "label": "New Prescription"},
                {"path": "/customers", "label": "Customers"},
                {"path": "/crm/recalls", "label": "Recall Due List"},
                {"path": "/appointments", "label": "Appointments"},
                {"path": "/appointments/day", "label": "Appointment Diary"},
            ]},
        ]},
        {"title": "Operations", "subs": [
            {"title": "Selling", "items": [
                {"path": "/pos", "label": "Point of Sale"},
                {"path": "/sales", "label": "Sales History"},
                {"path": "/dashboard", "label": "Dashboard"},
            ]},
        ]},
    ],
    "cashier": [
        {"title": "Operations", "subs": [
            {"title": "Selling", "items": [
                {"path": "/pos", "label": "Point of Sale"},
                {"path": "/sales", "label": "My Sales"},
                {"path": "/dashboard", "label": "Dashboard"},
                {"path": "/tryon", "label": "Photo Try-On"},
                {"path": "/try3d", "label": "3D Glasses Studio"},
            ]},
            {"title": "Customers", "items": [
                {"path": "/customers", "label": "Customers"},
                {"path": "/customers/new", "label": "New Customer"},
            ]},
        ]},
    ],
}


def _group_slug(title: str) -> str:
    return (title.lower().replace("&", " ").replace(",", " ")
            .replace("-", " ").split()[0] if title else "")


def nav_context(user) -> dict:
    tree = SIDEBAR.get(user.role, SIDEBAR["cashier"])
    # annotate leaves with hover help (shown as tooltips in sidebar + hubs)
    for group in tree:
        group["hub"] = "/hub/" + _group_slug(group["title"])
        for sub in group.get("subs", []):
            for it in sub.get("items", []):
                it["help"] = PAGE_HELP.get(it["path"]) or PAGE_HELP.get(
                    it["path"].rstrip("/").rsplit("/", 1)[0] + "/…") or ""
    return {
        "nav_items": NAV_ITEMS,
        "sidebar": tree,
        "sidebar_json": json.dumps(tree),
        "active_nav": "",  # set by routers
    }


# Hover help per page path (or prefix). Rendered as tooltips in the sidebar,
# section hubs and the top bar "?" chip.
PAGE_HELP: dict[str, str] = {
    "/dashboard": "Today's sales, margin, cash and alerts at a glance.",
    "/dashboard": "Business KPIs, charts and alerts — printable to PDF.",
    "/pos": "Sell to a walk-in customer: scan, take payment, print receipt.",
    "/sales": "Every invoice raised, with refunds and payment mix.",
    "/orders": "Customer orders awaiting delivery; convert to invoice here.",
    "/quotations": "Draft quotes; convert an accepted quote into an order.",
    "/credit-notes": "Record returns and issue credit notes to customers. The return reason is mandatory and must genuinely explain the return — it prints on the note.",
    "/advances": "Money taken before delivery; adjust on final invoice. The remaining balance stays in the customer deposit ledger until fully applied.",
    "/inventory": "Live stock per shop with reorder flags.",
    "/inventory/barcodes": "Generate and manage EAN-13 barcodes per product.",
    "/inventory/movements": "Append-only stock ledger: every unit in/out.",
    "/inventory/serials": "Physical serial-tracked items and their status.",
    "/inventory/adjust": "Post a stock correction after a miscount. Current on-hand and the after-value are shown live; the narration is mandatory and audited.",
    "/inventory/damages": "Record damaged/lost goods; writes off to shrinkage only when you press Write off. Recover restores stock if goods return. A genuine note is mandatory.",
    "/counts": "Physical stock take sessions and variances.",
    "/reorder": "What to buy next, based on levels and sales pace.",
    "/purchasing": "Purchase orders raised to suppliers.",
    "/purchasing/grns": "Receive goods against POs into stock.",
    "/purchasing/invoices": "Supplier bills with 3-way match and variances.",
    "/suppliers": "Supplier master data and balances.",
    "/transfers": "Move stock between shops; receive on the other side.",
    "/customers": "Customer master: contacts, loyalty, purchase history.",
    "/customers-duplicates": "Merge accidental duplicate customer records.",
    "/crm/recalls": "Customers due for a follow-up or re-check.",
    "/exams": "Clinical eye examination records.",
    "/appointments": "Book and manage customer appointments.",
    "/doctors": "Consulting optometrists and their schedules.",
    "/prescriptions": "Medical prescriptions issued after exams.",
    "/service/tickets": "Repairs and adjustments in the workshop.",
    "/lab/jobs": "Lens surfacing and fitting jobs with lab turnaround.",
    "/warranty": "Warranty claims registered against sold items. Claiming sends the card to the service desk; replacement/refund then follows as its own transaction — the original sale is never modified.",
    "/promotions": "Campaign discounts applied automatically at POS as line discounts. End a promo early if the campaign stops; past sales are unaffected.",
    "/accounting": "Double-entry general ledger with every posting.",
    "/accounting/journal": "Post a manual journal entry.",
    "/vouchers": "Receipts, payments and contra vouchers with GL posting.",
    "/accounting/financial-years": "Open/close years and manage opening balances.",
    "/accounting/journal/import": "Bulk-post journal entries from a CSV (Excel: Save As → CSV). Same date+memo rows form one balanced entry.",
    "/coa/import": "Bulk-create chart-of-accounts from CSV; existing codes are skipped.",
    "/accounting/day-book": "All journal activity for one day.",
    "/accounting/cash-book": "Cash in/out per day with running balance.",
    "/accounting/ageing": "Receivables/payables bucketed by days overdue.",
    "/recurring": "Journal templates that post on a schedule.",
    "/recon": "Match bank statement lines against the ledger.",
    "/coa": "Chart of accounts used by every posting.",
    "/accounting/receivables": "Open customer balances and record receipts.",
    "/accounting/payables": "Open supplier balances and record payments.",
    "/expenses": "Operating expenses with approval flow.",
    "/accounting/trial-balance": "Debit/credit totals per account.",
    "/accounting/pnl": "Profit & loss statement for the period.",
    "/accounting/balance-sheet": "Assets, liabilities and equity snapshot.",
    "/accounting/costing": "Cost elements and unit-cost analysis.",
    "/accounting/cost-centers": "Profit/cost centers for dimensional posting.",
    "/accounting/budgets": "Budget per account vs actual spend.",
    "/taxes": "Tax codes applied to products.",
    "/tax-settings": "GST/VAT configuration defaults.",
    "/gst": "GSTR-1 style summary of taxable sales.",
    "/assets": "Fixed asset register with depreciation.",
    "/asset-types": "Asset categories and depreciation profiles.",
    "/hr": "Employee lifecycle: leave, documents, reviews.",
    "/staff": "Staff, commission plans and purchaser attribution.",
    "/freelancers": "External promoters and their commission payouts.",
    "/payroll": "Monthly payroll runs and payslips.",
    "/shops": "Branch network with per-shop performance.",
    "/settings": "One screen for the company profile, app identity and the print layout each report audience sees. Writes config.yaml — the same file you can edit by hand. No restart needed.",
    "/access": "Grant or revoke screens per role. On/Off override the built-in policy; Default falls back to it. Applies immediately.",
    "/portability": "Export the whole database as a version-safe JSON port file, or import one — restore (snapshot) or merge (upsert by uuid).",
    "/franchise": "Franchise outlets and royalty calculations.",
    "/corporate": "Corporate/insurance bulk accounts.",
    "/funnel": "Footfall → exam → sale conversion funnel.",
    "/recommendations": "AI product suggestions ranked by prescription match, loyalty tier, purchase history and active promotions — pick a customer and press Suggest.",
    "/reports": "Management reports: sales, margins, ageing, exports.",
    "/reports/builder": "Ad-hoc queries across sales and stock data.",
    "/reports/training": "Load a sample trading history or wipe all transactions (master data kept).",
    "/help/training": "Step-by-step training: from a clean ledger through every daily workflow.",
    "/camps": "Outreach eye camps and their conversions.",
    "/subscriptions": "Contact-lens subscription plans.",
    "/approvals": "Documents waiting for your approval.",
    "/tasks": "Follow-up tasks assigned to staff.",
    "/sync": "Branch↔HQ change sync console and merge log.",
    "/products": "Product catalogue, prices and tax codes.",
    "/users": "User accounts, roles and permissions.",
    "/audit": "Audit trail of record changes and backups.",
    "/help": "User guide with role-based how-tos.",
    "/search": "Find any customer, product, invoice, order or supplier.",
}
