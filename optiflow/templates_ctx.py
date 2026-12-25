"""Template context helpers: nav + sidebar, rendered per role."""
import copy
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

# Original 3-level tree (Group → Subgroup → Leaf). It is the source of truth
# for every role's screens and labels, and still drives the section hub pages
# (/hub/<slug>) and the grouping on the Role Access Matrix. The left sidebar
# itself renders the flat SIDEBAR built from it further below.
SIDEBAR_SECTIONS = {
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
                {"path": "/inventory/verify", "label": "Verify Stock"},
                {"path": "/inventory/racks", "label": "Rack Numbers"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/inventory/labels", "label": "Print Barcode Labels"},
                {"path": "/inventory/labels/settings", "label": "Barcode & Label Settings"},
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
                {"path": "/head-office", "label": "Head Office"},
                {"path": "/stock-requests", "label": "Stock Requests"},
                {"path": "/returns", "label": "Material Returns"},
            ]},
        ]},
        {"title": "CRM & Clinic", "subs": [
            {"title": "Customers", "items": [
                {"path": "/customers", "label": "Customers"},
                {"path": "/customers/new", "label": "New Customer"},
                {"path": "/customer-app", "label": "Customer App"},
                {"path": "/customers-duplicates", "label": "Duplicate Customers"},
                {"path": "/crm/recalls", "label": "Recall Due List"},
            ]},
            {"title": "Clinic", "items": [
                {"path": "/visits", "label": "Patient Visits"},
                {"path": "/exams", "label": "Test Records"},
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
                {"path": "/tax-categories", "label": "Tax & HSN by Category"},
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
                {"path": "/head-office/shop-accounts", "label": "Shop Accounts"},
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
                {"path": "/reports/training", "label": "Data Reset"},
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
                {"path": "/customer-app", "label": "Customer App"},
                {"path": "/quotations", "label": "Quotations"},
                {"path": "/approvals", "label": "Approvals"},
                {"path": "/tasks", "label": "Tasks & Follow-ups"},
            ]},
        ]},
        {"title": "Stock & Purchasing", "subs": [
            {"title": "Inventory", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/verify", "label": "Verify Stock"},
                {"path": "/inventory/racks", "label": "Rack Numbers"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/inventory/labels", "label": "Print Barcode Labels"},
                {"path": "/inventory/labels/settings", "label": "Barcode & Label Settings"},
                {"path": "/inventory/damages", "label": "Damage Register"},
                {"path": "/transfers", "label": "Transfers"},
                {"path": "/stock-requests", "label": "Stock Requests"},
                {"path": "/returns", "label": "Material Returns"},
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
                {"path": "/visits", "label": "Patient Visits"},
                {"path": "/exams", "label": "Test Records"},
                {"path": "/exams/new", "label": "New Exam"},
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
        ]},
    ],
    # the head office person: not a shop. Answers the shops' stock requests,
    # buys from suppliers and moves stock between shops.
    "head_office": [
        {"title": "Head Office", "subs": [
            {"title": "Every day", "items": [
                {"path": "/head-office", "label": "Head Office"},
                {"path": "/head-office/buy", "label": "Buy from a Supplier"},
                {"path": "/transfers", "label": "Stock Moves"},
                {"path": "/head-office/shop-accounts", "label": "Shop Accounts"},
                {"path": "/returns", "label": "Returns from Shops"},
                {"path": "/track", "label": "Track a Parcel"},
            ]},
            {"title": "Buying", "items": [
                {"path": "/purchasing", "label": "Purchase Orders"},
                {"path": "/purchasing/grns", "label": "Goods Receipts"},
                {"path": "/suppliers", "label": "Suppliers"},
                {"path": "/reorder", "label": "Reorder Suggestions"},
            ]},
            {"title": "Stock", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/verify", "label": "Verify Stock"},
                {"path": "/inventory/racks", "label": "Rack Numbers"},
                {"path": "/inventory/movements", "label": "Stock Movements"},
                {"path": "/products", "label": "Products & Prices"},
            ]},
            {"title": "Network", "items": [
                {"path": "/shops", "label": "Shops & Branches"},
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
    "hr_officer": [
        {"title": "People", "subs": [
            {"title": "Staff", "items": [
                {"path": "/dashboard", "label": "Dashboard"},
                {"path": "/staff", "label": "Staff"},
                {"path": "/hr", "label": "HR Management"},
                {"path": "/payroll", "label": "Payroll"},
                {"path": "/freelancers", "label": "Freelance Promoters"},
            ]},
            {"title": "Reports", "items": [
                {"path": "/reports/productivity", "label": "Staff Productivity"},
                {"path": "/reports", "label": "Management Reports"},
            ]},
        ]},
    ],
    "technician": [
        {"title": "Clinic", "subs": [
            {"title": "Eye Care", "items": [
                {"path": "/visits", "label": "Patient Visits"},
                {"path": "/exams/new", "label": "Eye Test"},
                {"path": "/exams", "label": "Test Records"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
                {"path": "/customers", "label": "Customers"},
            ]},
            {"title": "Overview", "items": [
                {"path": "/inventory", "label": "Stock Levels"},
                {"path": "/inventory/verify", "label": "Verify Stock"},
                {"path": "/inventory/racks", "label": "Rack Numbers"},
                {"path": "/inventory/barcodes", "label": "Barcode Management"},
                {"path": "/inventory/labels", "label": "Print Barcode Labels"},
                {"path": "/dashboard", "label": "Dashboard"},
            ]},
        ]},
    ],
    "optometrist": [
        {"title": "Clinic", "subs": [
            {"title": "Eye Care", "items": [
                {"path": "/dashboard", "label": "Dashboard"},
                {"path": "/exams/new", "label": "Eye Test"},
                {"path": "/customers", "label": "All Patients"},
                {"path": "/customers/new", "label": "New Patient"},
                {"path": "/visits", "label": "Patient Visits"},
                {"path": "/exams", "label": "Test Records"},
                {"path": "/prescriptions", "label": "Medical Prescriptions"},
                {"path": "/prescriptions/new", "label": "New Prescription"},
                {"path": "/crm/recalls", "label": "Recall Due List"},
                {"path": "/appointments", "label": "Appointments"},
                {"path": "/appointments/day", "label": "Appointment Diary"},
            ]},
        ]},
    ],
    "doctor": [
        {"title": "Clinic", "subs": [
            {"title": "Eye Care", "items": [
                {"path": "/exams", "label": "Test Records"},
                {"path": "/customers", "label": "All Patients"},
            ]},
        ]},
    ],
    "cashier": [
        {"title": "Operations", "subs": [
            {"title": "Selling", "items": [
                {"path": "/visits", "label": "Patient Visits"},
                {"path": "/pos", "label": "Point of Sale"},
                {"path": "/sales", "label": "My Sales"},
                {"path": "/orders", "label": "Sales Orders"},
                {"path": "/customer-app", "label": "Customer App"},
                {"path": "/orders/new", "label": "New Sales Order"},
                {"path": "/stock-requests", "label": "Stock Requests"},
                {"path": "/returns", "label": "Material Returns"},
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


def iter_items(group: dict):
    """Leaves of a sidebar group in either shape: flat ``items`` or ``subs``."""
    yield from group.get("items", [])
    for sub in group.get("subs", []):
        yield from sub.get("items", [])


# ---------------------------------------------------------------- flat sidebar
# Layout of the left sidebar: pinned daily screens, then flat sections.
# Each entry is (path, icon, secondary). Secondary items sit under the
# section's inline "More" toggle. Labels are NOT defined here — they are
# copied verbatim from each role's SIDEBAR_SECTIONS tree, and a role only
# gets the paths it already had there.
_P, _S = False, True
OTHERS = "Others"
SIDEBAR_LAYOUT: list[dict] = [
    {"title": "Core", "pinned": True, "items": [
        ("/dashboard", "home", _P), ("/visits", "users", _P), ("/pos", "cart", _P), ("/orders", "clipboard", _P),
        ("/sales", "receipt", _P), ("/customers", "users", _P), ("/exams", "eye", _P),
        ("/prescriptions", "file-text", _P), ("/appointments", "calendar", _P),
        ("/customer-app", "phone", _P),
    ]},
    {"title": "Billing", "items": [
        ("/orders/new", "plus", _P), ("/quotations", "file-text", _P), ("/credit-notes", "undo", _P),
        ("/advances", "wallet", _P), ("/accounting/receivables", "arrow-down", _P),
    ]},
    {"title": "Stock", "items": [
        ("/inventory", "box", _P), ("/transfers", "swap", _P),
        ("/head-office", "store", _P), ("/stock-requests", "inbox", _P), ("/returns", "undo", _P),
        ("/inventory/verify", "check-square", _P), ("/inventory/racks", "hash", _S),
        ("/inventory/movements", "activity", _P), ("/inventory/barcodes", "barcode", _P),
        ("/inventory/labels", "tag", _P), ("/inventory/labels/settings", "settings", _S),
        ("/inventory/serials", "hash", _S), ("/inventory/adjust", "sliders", _S),
        ("/inventory/damages", "alert", _S), ("/counts", "check-square", _S),
        ("/reorder", "refresh", _S),
    ]},
    {"title": "Purchase", "items": [
        ("/purchasing", "clipboard", _P), ("/purchasing/new", "plus", _P),
        ("/purchasing/grns", "truck", _P), ("/purchasing/invoices", "receipt", _P),
        ("/suppliers", "factory", _P), ("/accounting/payables", "arrow-up", _P),
        ("/backorders", "clock", _S),
    ]},
    {"title": "Clinic & Service", "items": [
        ("/prescriptions/new", "plus", _P),
        ("/appointments/day", "calendar", _P), ("/lab/jobs", "flask", _P),
        ("/service/tickets", "tool", _P),
        ("/doctors", "stethoscope", _S), ("/warranty", "shield", _S),
        ("/crm/recalls", "bell", _S),
    ]},
    {"title": "Catalog & Masters", "items": [
        ("/products", "tag", _P), ("/customers/new", "user-plus", _P),
        ("/shops", "store", _P), ("/head-office/shop-accounts", "wallet", _P),
    ]},
    {"title": "Accounting", "items": [
        ("/expenses", "wallet", _P), ("/accounting", "book", _P),
        ("/vouchers", "ticket", _P), ("/accounting/day-book", "book-open", _P),
        ("/accounting/cash-book", "cash", _P), ("/accounting/pnl", "trending", _P),
        ("/accounting/trial-balance", "scale", _P),
        ("/accounting/balance-sheet", "columns", _S),
        ("/accounting/ageing", "clock", _S), ("/accounting/journal", "edit", _S),
        ("/accounting/financial-years", "calendar", _S),
        ("/recon", "link", _S), ("/coa", "list", _S),
        ("/tax-categories", "percent", _P), ("/taxes", "percent", _S), ("/tax-settings", "settings", _S),
    ]},
    {"title": "Reports", "items": [
        ("/reports", "bar-chart", _P), ("/gst", "percent", _P),
        ("/reports/brands", "tag", _P),
        ("/reports/productivity", "activity", _P),
        ("/audit", "eye", _P),
    ]},
    {"title": "People & Growth", "items": [
        ("/staff", "users", _P), ("/hr", "id-card", _P), ("/payroll", "cash", _P),
        ("/promotions", "megaphone", _P),
    ]},
    {"title": "Admin", "items": [
        ("/users", "user", _P), ("/access", "lock", _P), ("/settings", "settings", _P),
        ("/sync", "refresh", _P), ("/portability", "database", _P),
        ("/approvals", "check-square", _S),
        ("/help", "help", _S),
    ]},
    # screens outside the daily patient-to-payment work
    {"title": OTHERS, "items": [
        ("/tryon", "camera", _P), ("/try3d", "glasses", _P), ("/recommendations", "sparkle", _P),
        ("/subscriptions", "repeat", _P),
        ("/camps", "tent", _P), ("/referrals", "share", _P), ("/birthdays", "gift", _P),
        ("/messages", "message", _P), ("/feedback", "star", _P), ("/freelancers", "user-plus", _P),
        ("/franchise", "network", _P), ("/corporate", "briefcase", _P), ("/insurance", "umbrella", _P),
        ("/assets", "archive", _P), ("/asset-types", "layers", _P), ("/calibrations", "gauge", _P),
        ("/compliance", "shield", _P), ("/tasks", "check", _P),
        ("/accounting/costing", "pie", _P), ("/accounting/cost-centers", "target", _P), ("/accounting/budgets", "target", _P),
        ("/reports/budgets", "target", _P), ("/recurring", "repeat", _P), ("/accounting/journal/import", "upload", _P),
        ("/coa/import", "upload", _P), ("/petty", "coins", _P),
        ("/procurement", "trending", _P), ("/funnel", "funnel", _P), ("/reports/builder", "grid", _P),
        ("/exams/new", "plus", _P),
        ("/customers-duplicates", "copy", _P), ("/help/training", "graduation", _P),
        ("/reports/training", "trash", _P),
    ]},
]


# A role whose pinned screens differ from the shared Core list. The rest of
# that role's Core screens move to the top of the Clinic & Service section.
PINNED_FOR: dict[str, list[tuple[str, str]]] = {
    "doctor": [("/exams", "file-text"), ("/customers", "users")],
    "head_office": [("/head-office", "home"), ("/head-office/buy", "cart"), ("/transfers", "swap"),
                    ("/inventory", "box"), ("/track", "truck")],
    "optometrist": [("/dashboard", "home"), ("/exams/new", "eye"), ("/exams", "file-text"), ("/customers", "users"),
                    ("/customers/new", "user-plus")],
}


def build_flat_sidebar(tree: list, pinned: list[tuple[str, str]] | None = None,
                       more: dict[str, str] | None = None) -> list:
    """Flat 2-level sidebar for one role, from that role's 3-level tree.

    Keeps exactly the role's paths and labels, plus `more` (path -> label):
    screens the Role Access Matrix switched on for the role. Each original group's hub
    (/hub/<slug>) is attached to the flat section holding most of its screens,
    so every hub page stays one click away.
    """
    labels: dict[str, str] = {}
    for group in tree:
        for it in iter_items(group):
            labels.setdefault(it["path"], it["label"])
    for path, label in (more or {}).items():
        labels.setdefault(path, label)
    out: list[dict] = []
    placed: set[str] = set()
    layout = SIDEBAR_LAYOUT
    if pinned:
        core = next(s for s in SIDEBAR_LAYOUT if s.get("pinned"))
        mine = {p for p, _ in pinned}
        rest = [it for it in core["items"] if it[0] not in mine]
        layout = [{"title": core["title"], "pinned": True, "items": [(p, i, _P) for p, i in pinned]},
                  *({**s, "items": rest + s["items"]} if s["title"] == "Clinic & Service" else s
                    for s in SIDEBAR_LAYOUT if not s.get("pinned"))]
    for sec in layout:
        items = []
        for path, icon, secondary in sec["items"]:
            if path in labels and path not in placed:
                placed.add(path)
                it = {"path": path, "label": labels[path], "icon": icon}
                if secondary:
                    it["secondary"] = True
                items.append(it)
        if items:
            out.append({"title": sec["title"], "pinned": bool(sec.get("pinned")),
                        "items": items, "hubs": []})
    # safety net: a screen missing from SIDEBAR_LAYOUT is never dropped
    extra = [{"path": p, "label": l, "icon": "dot"} for p, l in labels.items()
             if p not in placed]
    if extra:
        if not out or out[-1]["title"] != OTHERS:
            out.append({"title": OTHERS, "pinned": False, "items": [], "hubs": []})
        out[-1]["items"] += extra
    # attach each original group's hub to its best-matching flat section
    sections = ([s for s in out if not s["pinned"] and s["title"] != OTHERS]
                or [s for s in out if not s["pinned"]])
    for group in tree:
        paths = {it["path"] for it in iter_items(group)}
        if not sections:
            break
        def held(s, paths=paths):
            return sum(i["path"] in paths for i in s["items"])
        best = max(sections, key=held)
        if not held(best):  # all its screens are under Others
            best = max((s for s in out if not s["pinned"]), key=held)
        best["hubs"].append({"hub": "/hub/" + _group_slug(group["title"]),
                             "title": group["title"]})
    return out


SIDEBAR: dict[str, list] = {role: build_flat_sidebar(tree, PINNED_FOR.get(role))
                            for role, tree in SIDEBAR_SECTIONS.items()}


def screens() -> list[dict]:
    """Every screen the Role Access Matrix can switch: those of the admin's
    menu, the ones only another role's menu has, and the top bar."""
    out: dict[str, dict] = {}
    for role in ["admin", *(r for r in SIDEBAR_SECTIONS if r != "admin")]:
        for group in SIDEBAR_SECTIONS[role]:
            for it in iter_items(group):
                out.setdefault(it["path"], {"path": it["path"], "label": it["label"], "group": group["title"]})
    for it in NAV_ITEMS:
        out.setdefault(it["path"], {"path": it["path"], "label": it["label"], "group": "Top bar"})
    return sorted(out.values(), key=lambda s: (s["group"], s["path"]))


SCREEN_LABELS: dict[str, str] = {s["path"]: s["label"] for s in screens()}


def menu(role: str) -> list:
    """The role's sidebar, with the screens the matrix switched on for it."""
    from .services import access
    role = role if role in SIDEBAR else "cashier"
    own = {it["path"] for g in SIDEBAR[role] for it in g["items"]}
    more = {p: SCREEN_LABELS[p] for p in access.granted(role) if p in SCREEN_LABELS and p not in own}
    if not more:
        return copy.deepcopy(SIDEBAR[role])
    return build_flat_sidebar(SIDEBAR_SECTIONS[role], PINNED_FOR.get(role), more)


def _help_for(path: str) -> str:
    return PAGE_HELP.get(path) or PAGE_HELP.get(
        path.rstrip("/").rsplit("/", 1)[0] + "/…") or ""


def nav_context(user) -> dict:
    tree = menu(user.role)
    # annotate leaves with hover help (shown as tooltips in the sidebar)
    for group in tree:
        for it in group["items"]:
            it["help"] = _help_for(it["path"])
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
    "/dashboard": "Your role’s key figures and shortcuts.",
    "/pos": "Sell to a walk-in customer: scan, take payment, print receipt.",
    "/sales": "Every invoice raised, with refunds and payment mix.",
    "/orders": "Customer orders awaiting delivery; convert to invoice here.",
    "/quotations": "Draft quotes; convert an accepted quote into an order.",
    "/credit-notes": "Record returns and issue credit notes to customers. The return reason is mandatory and must genuinely explain the return — it prints on the note.",
    "/advances": "Money taken before delivery; adjust on final invoice. The remaining balance stays in the customer deposit ledger until fully applied.",
    "/inventory": "Live stock per shop with reorder flags.",
    "/inventory/verify": "Type a rack number to list its products with current stock, then type or scan what is physically there. Finishing corrects the stock by the difference.",
    "/inventory/racks": "Which rack each product is kept in, shop by shop.",
    "/inventory/barcodes": "Generate and manage EAN-13 barcodes per product.",
    "/inventory/labels": "Pick products and print their frame tags on the label printer, or labels on A4 label paper. Copies start at the stock on hand or the quantity received.",
    "/inventory/labels/settings": "Barcode type, what each label shows, and the size of the stickers or the A4 sheet. One company default; any shop can keep its own.",
    "/inventory/labels/lens": "One label for the packet of each custom lens: its barcode and the order it belongs to.",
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
    "/head-office": "Buy, check and send stock to the shops and franchises, and follow every parcel.",
    "/head-office/shop-accounts": "What each shop was charged for stock from head office, what it has paid and what it still owes.",
    "/head-office/buy": "Order from a supplier, for head office stock or for one shop. Everything is checked at head office first.",
    "/track": "Find a parcel by its tracking code.",
    "/stock-requests": "Ask the head office for stock; follow each request until it arrives.",
    "/customers": "Every patient on file: search by name, phone or MRD number of anyone on the account.",
    "/customer-app": "Sign-ups, orders and eye test bookings customers made on their phones.",
    "/customers-duplicates": "Merge accidental duplicate customer records.",
    "/crm/recalls": "Customers due for a follow-up or re-check.",
    "/returns": "Give back ordered goods that are damaged, wrong or not needed; head office decides what happens to them.",
    "/visits": "Every patient's way through the shop: register, eye test, doctor, choosing glasses, order and payment.",
    "/exams": "Every eye test result given out: search by name, phone, MRD or prescription number, and reprint.",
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
    "/tax-categories": "HSN code and GST rate for frames, sunglasses, lenses and every other item type, and each branch's GSTIN.",
    "/taxes": "Tax codes applied to products.",
    "/tax-settings": "GST/VAT configuration defaults.",
    "/gst": "GSTR-1 style summary of taxable sales.",
    "/assets": "Fixed asset register with depreciation.",
    "/asset-types": "Asset categories and depreciation profiles.",
    "/hr": "Employee lifecycle: leave, documents, reviews.",
    "/staff": "Staff, commission plans and purchaser attribution.",
    "/freelancers": "External promoters and their commission payouts.",
    "/payroll": "Monthly payroll runs and payslips.",
    "/shops": "Branches and franchises, the rate each buys stock at, and how it performs.",
    "/settings": "One screen for the company profile, app identity and the print layout each report audience sees. Writes config.yaml — the same file you can edit by hand. No restart needed.",
    "/access": "Grant or revoke screens per role. On/Off override the built-in policy; Default falls back to it. Applies immediately.",
    "/portability": "Export the whole database as a version-safe JSON port file, or import one — restore (snapshot) or merge (upsert by uuid).",
    "/franchise": "Franchise outlets and royalty calculations.",
    "/corporate": "Corporate/insurance bulk accounts.",
    "/funnel": "Footfall → exam → sale conversion funnel.",
    "/recommendations": "AI product suggestions ranked by prescription match, loyalty tier, purchase history and active promotions — pick a customer and press Suggest.",
    "/reports": "Management reports: sales, margins, ageing, exports.",
    "/reports/builder": "Ad-hoc queries across sales and stock data.",
    "/reports/training": "Wipe all transactions and start clean (master data is kept).",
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


# Section hub pages read the original tree directly; give its leaves the same
# hover help the sidebar shows.
for _tree in SIDEBAR_SECTIONS.values():
    for _group in _tree:
        for _it in iter_items(_group):
            _it["help"] = _help_for(_it["path"])
