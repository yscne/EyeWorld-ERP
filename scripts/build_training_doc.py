"""Build OptiFlow_Training_Guide.docx — full training document with chapters,
narrations and app screenshots. Images come from optiflow/static/img/docs."""
import os
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG = os.path.join(ROOT, "optiflow", "static", "img", "docs")
OUT = os.path.join(ROOT, "deploy", "OptiFlow_Training_Guide.docx")

BRAND = RGBColor(0x0E, 0x4C, 0x5C)
GREY = RGBColor(0x55, 0x60, 0x6B)

doc = Document()

# base styles
st = doc.styles["Normal"]
st.font.name = "Calibri"
st.font.size = Pt(10.5)
for name, size, color, bold in [("Heading 1", 20, BRAND, True),
                                ("Heading 2", 14, BRAND, True),
                                ("Heading 3", 12, RGBColor(0x1F, 0x62, 0x77), True)]:
    s = doc.styles[name]
    s.font.name = "Calibri"
    s.font.size = Pt(size)
    s.font.color.rgb = color
    s.font.bold = bold


def para(text, italic=False, bold=False, size=None, color=None, style=None,
         align=None, space_after=6):
    p = doc.add_paragraph(style=style)
    r = p.add_run(text)
    r.italic = italic
    r.bold = bold
    if size:
        r.font.size = Pt(size)
    if color:
        r.font.color.rgb = color
    if align:
        p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    return p


def bullet(text, bold_prefix=None):
    p = doc.add_paragraph(style="List Bullet")
    if bold_prefix:
        r = p.add_run(bold_prefix + " — ")
        r.bold = True
        p.add_run(text)
    else:
        p.add_run(text)
    p.paragraph_format.space_after = Pt(3)
    return p


def step(n, text):
    p = doc.add_paragraph()
    r = p.add_run(f"Step {n}.  ")
    r.bold = True
    r.font.color.rgb = BRAND
    p.add_run(text)
    p.paragraph_format.space_after = Pt(4)
    return p


def check(text):
    p = doc.add_paragraph()
    r = p.add_run("✓ Check:  ")
    r.bold = True
    r.font.color.rgb = RGBColor(0x15, 0x80, 0x3D)
    p.add_run(text)
    p.paragraph_format.space_after = Pt(8)
    return p


def narr(text):
    p = doc.add_paragraph()
    r = p.add_run("Narration — ")
    r.bold = True
    r.italic = True
    r.font.color.rgb = GREY
    r2 = p.add_run(text)
    r2.italic = True
    r2.font.color.rgb = GREY
    p.paragraph_format.space_after = Pt(8)
    return p


def shot(fname, caption, width=6.4):
    path = os.path.join(IMG, fname)
    if not os.path.exists(path):
        return
    doc.add_picture(path, width=Inches(width))
    doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    c = para(caption, italic=True, size=8.5, color=GREY,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=12)
    c.paragraph_format.space_before = Pt(2)


def pagebreak():
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def kbox(text):
    t = doc.add_table(rows=1, cols=1)
    t.style = "Table Grid"
    cell = t.cell(0, 0)
    cell.paragraphs[0].add_run(text).bold = True
    shade = OxmlElement("w:shd")
    shade.set(qn("w:fill"), "E8F1F5")
    cell._tc.get_or_add_tcPr().append(shade)
    para("", space_after=2)


def table(headers, rows, widths=None):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Light Grid Accent 1"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = ""
        r = c.paragraphs[0].add_run(h)
        r.bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = str(v)
    para("", space_after=4)
    return t

# ============================================================ COVER
para("", space_after=60)
para("OptiFlow Retail Suite", align=WD_ALIGN_PARAGRAPH.CENTER, size=34, bold=True, color=BRAND)
para("Full Training Guide", align=WD_ALIGN_PARAGRAPH.CENTER, size=22, color=GREY)
para("", space_after=20)
para("A complete hands-on course for optical retail teams: from a clean ledger to running every "
     "function of a chain of shops — cashier counter, front shop & clinic, purchasing, stock, "
     "accounting, month-end management accounts, service, insurance, assets, HR, multi-shop "
     "sync and the growth tools.",
     align=WD_ALIGN_PARAGRAPH.CENTER, size=12)
para("", space_after=30)
kbox("How to use this document: each chapter opens with a Narration (the story of WHY), then "
     "numbered steps saying exactly what to click, then a ✓ Check telling you where in the books "
     "to verify the numbers. All sample figures come from the Training Data loader (Chapter 2), "
     "so every expected number is real. Screenshots are real captures of the app with key "
     "controls highlighted. The in-app version of this course lives at /help/training.")
para("", space_after=30)
table(["Login", "Role", "What it sees"],
      [["admin / OptiFlow#Admin1", "admin", "Everything: all sections, users, sync, audit, training data"],
       ["manager / OptiBoss#22x", "manager", "Shop floor: POS, selling, stock, purchasing, clinic, service, HR-lite, reports"],
       ["cashier / Counter#Sale7", "cashier", "The counter: POS, own sales, customers"],
       ["accountant / Ledger#Pro55", "accountant", "The books: GL, AP/AR, statements, costing, budgets, payroll, tax"],
       ["hr / People#First9", "hr", "People: HR, leave, attendance, staff files, compliance"],
       ["optometrist / EyeExam#2026", "optometrist", "The clinic: exams, quick console, prescriptions, appointments + POS"]])
pagebreak()

# ============================================================ TOC
doc.add_heading("Contents", level=1)
toc = ["1. Orientation — the map of OptiFlow",
       "2. Clean slate — Training Data (reset & load)",
       "3. The cashier's day — POS",
       "4. Front shop & clinic — customers, exams, prescriptions (CRM)",
       "5. Selling on order — quotations, orders, deposits, returns",
       "6. Purchasing & stock — PO → GRN → supplier invoice",
       "7. Cash, expenses & bank",
       "8. Month-end & management accounts (Finance)",
       "9. Service, warranty, lab & insurance",
       "10. Assets & people (HR, payroll, commissions)",
       "11. Multi-shop — transfers, sync, franchise, governance",
       "12. Growth — camps, campaigns, subscriptions, AI recommendations",
       "13. Administration — products, users, audit, backup"]
for line in toc:
    para(line, bold=True, space_after=4)
pagebreak()

# ============================================================ CH 1
doc.add_heading("1. Orientation — the map of OptiFlow", level=1)
narr("Before touching a single button, get the lay of the land. OptiFlow is two apps in one — "
     "the head-office console and the shop till — sharing one design, so staff who move between "
     "branches never relearn anything. Five minutes here saves hours later.")
shot("d1_dashboard.png", "Fig 1. The HQ Dashboard: today's sales, month result, stock value and alerts at a glance.")
doc.add_heading("1.1 Two modes, one codebase", level=2)
bullet("the central office. Consolidates every branch; holds the group chart of accounts, procurement, costing, budgets, HR, assets, franchise network and the sync console.", "HQ node")
bullet("an identical app per branch. POS, its own stock ledger, customers, exams, orders, day-to-day expenses and staff. Trades offline-safe and synchronises with HQ.", "Shop node")
doc.add_heading("1.2 Finding anything", level=2)
shot("crop_topbar.png", "Fig 2. Top bar: global search first, four pinned links, More ▾ menu (modules + account actions), ? help chip, user box with hover tooltip.", 6.9)
bullet("sits first; press ⏎ for the results page (⌘/Ctrl+K focuses it).", "Search box")
bullet("Dashboard, POS, Inventory, Purchasing.", "Pinned links")
bullet("all remaining modules plus account actions (User accounts, Change password, Logout).", "More ▾")
bullet("username + role badge; hover for full name and scope (all shops / this branch).", "User box")
bullet("9 sections; hover items for one-line help; section titles open hub pages with KPI cards and function tiles.", "Left sidebar")
doc.add_heading("1.3 The documents you will post", level=2)
table(["Document", "Where", "Short name"],
      [["POS sale (till receipt)", "POS", "Sale"],
       ["Quotation", "Quotations", "QTN"],
       ["Sales order (deposit / to-deliver)", "Sales Orders", "SO"],
       ["Customer invoice from order", "order page → Deliver & invoice", "SI"],
       ["Credit note (return / debt note)", "Credit Notes", "CN"],
       ["Purchase order", "Purchase Orders", "PO"],
       ["Goods receipt", "Goods Receipts", "GRN"],
       ["Supplier invoice (bill)", "Purchase Invoices", "PI"],
       ["Expense claim", "Expenses", "EXP"],
       ["Petty cash spend / top-up", "Petty Cash", "PC"],
       ["Receipt / payment / contra voucher", "Vouchers", "VCH"],
       ["Manual journal", "Manual Journal", "JE"]])
pagebreak()

# ============================================================ CH 2
doc.add_heading("2. Clean slate — Training Data (reset & load)", level=1)
narr("Every good course needs a sandbox. This chapter gives you a realistic three-month trading "
     "history in twenty seconds — and a reset button, so mistakes cost nothing. Load it now: "
     "every later 'you should see…' refers to this data.")
shot("h20_training.png", "Fig 3. Training Data: the loader card (top) and the red reset zone (bottom).")
doc.add_heading("2.1 Reset — wipe transactions, keep master data", level=2)
step(1, "Open Insights → Training Data and scroll to the red card 'Reset data — clear all transactions'.")
step(2, "Type RESET in the confirm box, press Reset all transactions, and confirm the browser prompt.")
step(3, "Read the green banner: it lists how many rows were cleared per area (sales, purchases, journals, expenses, exams…).")
check("What survives: chart of accounts, products & prices, customers, suppliers, staff, shops, users, cost centers & elements, doctors, insurance providers, tax settings. The trial balance must net 0.00.")
doc.add_heading("2.2 Load the sample trading history", level=2)
step(1, "Pick 3 months and 6 shops (full chain); tick 'Reset ledger first' for a clean reload.")
step(2, "Press Load trading history — you land on the Dashboard with a 'training data loaded' banner.")
step(3, "You now have ~500 sales, purchases for 6 shops, 16 supplier bills, month-end expenses tagged to cost centers, exams, camps, claims, leaves, budgets.")
check("Profit & Loss shows the story: steady month 1 → renovation dip in month 2 → +35% boom in month 3. Trial balance still nets 0.00.")
pagebreak()

# ============================================================ CH 3 (POS)
doc.add_heading("3. The cashier's day — POS", level=1)
narr("The counter is where the business breathes. Every sale is four interactions: open shift, "
     "add items, tender, complete — and behind the scenes the stock ledger, the tax register "
     "and the journal all move with you, without a single extra click.")
shot("crop_pos_main.png", "Fig 4. The POS: product tiles left, running cart right with tax and total.")
doc.add_heading("3.1 Open the shift", level=2)
step(1, "POS → Open shift with your opening float (e.g. 200.00). The till is now accountable — every sale, refund and the closing count belong to this shift.")
doc.add_heading("3.2 A walk-in cash sale", level=2)
step(1, "Leave the customer as Walk-in. Click products to add them — a frame, a blue-cut lens, an eye test. Watch the tax line and total update.")
step(2, "Tender Cash, enter the amount received, complete. Print or screenshot the receipt.")
check("Accounting effect of one cash sale (Day Book): Dr Cash · Cr Sales revenue · Cr VAT payable (15%). Cost side: Dr Cost of goods sold · Cr Stock — visible on the P&L as revenue + COS, and stock drops on Stock Levels.")
doc.add_heading("3.3 A credit sale to a known customer", level=2)
step(1, "New sale → pick a customer (type 2 letters). Add an item, tender Credit → 'charge to account'. This books accounts receivable — the customer now owes the shop.")
step(2, "Collect later: Record receipt on the AR page or from the customer page; the Cash Book shows the receipt.")
check("Receivables (AR) shows the customer's open balance; Ageing buckets it by days overdue.")
doc.add_heading("3.4 Refunds & loyalty", level=2)
step(1, "Sales History → open any sale → Refund (full or per-line). The refund restocks items and reverses tax/cash.")
step(2, "Loyalty: 1.00 spent = 1 point; 1 pt = 0.01 discount at POS. Tiers: silver → gold (500) → platinum (2000).")
check("After a refund: P&L revenue reduced, item back on stock, Credit Notes lists it.")
doc.add_heading("3.5 Close the shift", level=2)
step(1, "POS → Close shift: count the drawer, enter counted cash. OptiFlow compares to expected = float + cash sales − refunds − payouts and books over/short.")
check("Cash Book shows the day's cash in/out with running balance; over/short appears in the Day Book.")
pagebreak()

# ============================================================ CH 4 (CRM)
doc.add_heading("4. Front shop & clinic — customers, exams, prescriptions (CRM)", level=1)
narr("The clinical side is what makes an optical shop different — and it feeds selling: "
     "no Rx, no lenses. Appointments become exams, exams produce recalls, recalls bring "
     "customers back. This is the repeat-revenue engine.")
shot("s2_customers.png", "Fig 5. Customers on the shop node: search-first table with loyalty tier and phone.")
doc.add_heading("4.1 Customers", level=2)
step(1, "Customers → New Customer: name, phone, birth date (drives Birthdays and age-based recommendations), notes. The customer page holds purchase history, loyalty, Rx files, communication log and recalls.")
step(2, "Double entry? Duplicate Customers finds same-phone twins → Merge keeps one record with all history.")
doc.add_heading("4.2 Appointments", level=2)
shot("s4_appts.png", "Fig 6. Appointments list; completed appointments convert into exam records.")
step(1, "Appointments → book an eye exam with a doctor. The Appointment Diary shows the day's schedule.")
step(2, "When the patient arrives, mark completed — it converts into an exam record.")
doc.add_heading("4.3 The eye exam", level=2)
shot("s3_exams.png", "Fig 7. Eye Exams: full optometry fields per eye; each exam links to the Rx card, recall and customer history.")
step(1, "Fast path: Clinical Quick Console — retinoscopy/refraction straight into the customer's file.")
step(2, "Full path: Eye Exams → New Exam — visual acuity, SPH/CYL/AX/ADD per eye, PD, IOP, colour vision, medical & lifestyle history. Save → print the Rx card.")
step(3, "OptiFlow auto-schedules a recall: 6 months for kids, 12 for prescription wearers, 24 otherwise. See CRM → Recall Due List.")
doc.add_heading("4.4 Contact-lens fits & medical prescriptions", level=2)
step(1, "Record a contact-lens fit on the customer (brand, base curve, diameter, power per eye). Fits expire — POS warns on an expired fit.")
step(2, "Doctor-issued medical prescriptions (medicines/tests master) live separately from the optical Rx — both print.")
check("Conversion Funnel counts footfall → exams → sales. After chapters 3–4 it has real numbers.")
pagebreak()

# ============================================================ CH 5
doc.add_heading("5. Selling on order — quotations, orders, deposits, returns", level=1)
narr("The till is for walk-ins; selling documents handle everything that spans time — waiting "
     "for lenses, deposits, corporate buyers. A quotation never touches the books; an order "
     "with a deposit does.")
shot("h21_orders.png", "Fig 8. Sales Orders: deposit tracking, delivery and invoicing in one pipeline.")
doc.add_heading("5.1 Quotation → order", level=2)
step(1, "Quotations → New: build the quote (frames + lenses). Track status draft → sent → accepted/rejected/expired.")
step(2, "Convert an accepted quote — it becomes a sales order (or start directly in Orders → New).")
doc.add_heading("5.2 Sales orders, deposits & delivery", level=2)
step(1, "Open the order. Take a deposit — money in now, not revenue yet: it sits in Customer Advances.")
step(2, "When the lab calls: Deliver & invoice — stock moves out, the invoice (SI) posts, the deposit is applied against the balance.")
step(3, "Collect remaining cash (order page or AR). Wrong order? Cancel (returns any deposit).")
check("After delivering: P&L shows revenue; advance balance used up; Stock Movements shows the out-move. A quote-only customer has nothing posted.")
doc.add_heading("5.3 Returns (credit notes / 'debt notes')", level=2)
step(1, "Credit Notes → new credit note: pick the reason (faulty, wrong Rx, goodwill), value and tax.")
step(2, "A credit note reduces what the customer owes (or is refunded in cash). Accountants call it a sales return / debt note.")
check("AR: balance shrinks; P&L: returns reduce revenue; Day Book shows the CN journal.")
pagebreak()

# ============================================================ CH 6
doc.add_heading("6. Purchasing & stock — PO → GRN → supplier invoice", level=1)
narr("The buying cycle that fills the shelves — and the stock controls that keep it honest. "
     "Three documents in a fixed order: order it, receive it, bill it. The books only balance "
     "when all three agree; the 3-way match is where discrepancies surface.")
shot("h2_purchasing.png", "Fig 9. Purchase Orders hub: draft → submitted → partial → received pipeline.")
doc.add_heading("6.1 What to buy", level=2)
step(1, "Reorder Suggestions computes what is below reorder level from sales pace; Procurement Intelligence adds supplier price history and buying analytics.")
doc.add_heading("6.2 Raise the PO", level=2)
step(1, "New Purchase Order: pick the supplier, add lines (product, qty, unit cost), submit. POs commit nothing — no stock, no books.")
doc.add_heading("6.3 Receive the goods (GRN)", level=2)
shot("h3_grns.png", "Fig 10. Goods Receipts: receive against the PO (partial allowed, over-receipt blocked). Costs are VAT-inclusive.")
step(1, "Goods Receipts → receive against the PO. Costs are VAT-inclusive — input VAT is extracted at posting.")
step(2, "Stock is NOW live on the shelves: check Stock Levels and Movements.")
check("Journal: Dr Stock (net) · Dr Input VAT · Cr GRN clearing. Nothing hit P&L yet — goods are an asset until sold.")
doc.add_heading("6.4 The supplier's bill (PI) & paying it", level=2)
shot("h4_pi_new.png", "Fig 11. New Purchase Invoice: pick the PO, lines load automatically; optical fields beside price and tax.")
step(1, "Purchase Invoices → New: pick the supplier, select the PO from the dropdown — lines load automatically (remaining qty, PO cost). Adjust to match the paper bill, post: the 3-way match (PO vs GRN vs bill) flags variances — big mismatches land in the variance account.")
step(2, "The bill is now a payable. Payables (AP) → Record payment when you pay (cash or bank).")
check("Dr GRN clearing · Cr Accounts payable at bill time; Dr Accounts payable · Cr Cash/Bank at payment. Watch AP ageing and the supplier statement.")
doc.add_heading("6.5 Keeping stock honest", level=2)
shot("h5_inventory.png", "Fig 12. Stock Levels: per-shop quantity and value; the hub for counts, damages, serials and barcodes.")
bullet("fix a wrong count (asks reason, posts to shrinkage).", "Stock Adjustment")
bullet("full physical take: new session → enter counted qty per bin → post variances in one go.", "Stock Counts")
bullet("scratched frame? Record it (recoverable or write-off to shrinkage).", "Damage Register")
bullet("track high-value units by serial number; generate/assign EAN-13 codes and print shelf labels.", "Serial Items & Barcodes")
bullet("move stock between shops: create → other shop receives → both ledgers move (in-transit in between).", "Transfers")
check("Stock Report (date-wise): opening + purchases − sales − damages = closing, per category — reconcile against the GL stock account on the trial balance.")
pagebreak()

# ============================================================ CH 7
doc.add_heading("7. Cash, expenses & bank", level=1)
narr("Everything that touches cash outside the till: the petty-cash box, the bills you owe, "
     "the formal vouchers, and the monthly reconciliation against the bank statement.")
doc.add_heading("7.1 Petty cash", level=2)
shot("h22_petty.png", "Fig 13. Petty Cash: floats with live remaining balance, top-ups and spends.")
step(1, "Petty Cash → create a float for the shop ('Counter cash 500'). Top up from main cash/bank.")
step(2, "Spend: tea, taxi, courier — pick expense account + amount; the float's remaining balance updates live.")
check("Cash Book shows the top-up and each spend; P&L shows the expense lines.")
doc.add_heading("7.2 Expenses", level=2)
shot("h23_expenses.png", "Fig 14. Expenses: tag to cost center and cost element — this is what powers Cost Control.")
step(1, "Expenses → New: rent, salaries, electricity, marketing… tag to a cost center and cost element (direct vs indirect) when asked.")
step(2, "Big expenses may need sign-off — they appear in Approvals (manager/admin decides; audit trail kept).")
doc.add_heading("7.3 Vouchers", level=2)
step(1, "Vouchers → New: receipt (money in), payment (money out), or contra (cash ⇄ bank). Print for the file.")
doc.add_heading("7.4 Bank reconciliation & recurring journals", level=2)
step(1, "Bank Reconciliation: import the bank statement (CSV) → match lines against ledger payments/receipts → unmatched remainder = reconciling items.")
step(2, "Recurring Journals: rent every month, insurance instalments — create the template, press Post month when due.")
step(3, "Anything unusual: Manual Journal (balanced double entry; CSV import available).")
check("Day Book lists every journal for the day; trial balance must stay 0.00 after every posting.")
pagebreak()

# ============================================================ CH 8
doc.add_heading("8. Month-end & management accounts (Finance)", level=1)
narr("This is where the owner looks. Every chapter before this fed these statements. Month-end "
     "is a checklist, not an event: run depreciation → post payroll → recurring rent → bank "
     "recon → then read the story the numbers tell.")
shot("h6_pnl.png", "Fig 15. Profit & Loss on training data: steady month 1, renovation dip in month 2, +35% boom in month 3.")
doc.add_heading("8.1 The core statements", level=2)
table(["Page", "Question it answers"],
      [["Profit & Loss", "Are we profitable this period? Revenue − COS − expenses, per month; every figure drills into its postings."],
       ["Balance Sheet", "What we own vs owe today: stock, cash, assets, receivables, payables, VAT, equity."],
       ["Trial Balance", "Every account's debit/credit total — must net 0.00. The auditor's first stop."],
       ["Day Book", "All journal activity for one day, with documents."],
       ["Cash Book", "Cash in/out per day with running balance."],
       ["AR/AP Ageing", "Who owes us (and whom we owe) by days overdue — chase the red buckets."]])
shot("h7_tb.png", "Fig 16. Trial Balance: debits = credits, always; the fastest health check in the app.")
doc.add_heading("8.2 Costing & budgets", level=2)
shot("h8_costing.png", "Fig 17. Cost Control: expenses sliced by cost center (shop/lab/HQ) and element (direct/indirect); unit cost per eye test.")
step(1, "Cost Control: expenses by cost element and cost center — unit-cost per eye test, per job. Find which branch or activity bleeds.")
step(2, "Budgets: enter monthly budget per account → Budget vs Actual shows variance in red/green.")
doc.add_heading("8.3 Tax & year-end", level=2)
step(1, "GST Summary (GSTR-1): taxable sales by rate — your VAT return source; settings in Tax Settings.")
step(2, "Financial Years: open/close the year, carry opening balances.")
step(3, "Depreciation: Assets → Run depreciation (chapter 10) or a manual journal.")
doc.add_heading("8.4 The management reports suite", level=2)
shot("h10_reports.png", "Fig 18. Management Reports hub: trends, top products, margins and exports.")
bullet("which frame brands actually earn.", "Margins by Brand")
bullet("sales per salesperson (feeds commissions).", "Staff Productivity")
bullet("Budget vs Actual, date-wise Stock report.", "Budgets & stock")
bullet("pick a dataset, filters and columns, run, export CSV — the escape hatch for 'management wants a weird report'.", "Ad-hoc Report Builder")
bullet("sales.xlsx, inventory.xlsx, pnl.pdf, plus per-report CSV buttons.", "Exports")
check("Month-end checklist: run depreciation → post payroll → recurring journals (rent) → bank recon → read P&L → Budget vs Actual → Ageing → Balance Sheet → export the pack.")
pagebreak()

# ============================================================ CH 9
doc.add_heading("9. Service, warranty, lab & insurance", level=1)
narr("After-sales is trust — and margin. A frame that comes back with a loose hinge is either "
     "a cost or a loyalty moment, depending on how smoothly the ticket flows.")
shot("h11_service.png", "Fig 19. Service Tickets: received → in-workshop → ready → delivered.")
bullet("loose hinge, nose-pad swap: free under warranty or paid; paid tickets post income + parts used.", "Service Tickets")
bullet("every surfacing/fitting job traced: surfaced → fitted → ready → delivered, with promised date.", "Lab Jobs")
bullet("12-month frame warranties registered at sale; claim against one when the customer returns; claims approve/reject/replace.", "Warranties")
bullet("annual maintenance contracts for optometry equipment (auto next-due).", "Calibration & AMC")
bullet("bill Bupa / Tawuniya / MedGulf directly: claim per customer/policy → submitted → approved → paid (or rejected), patient's share computed from coverage; the insurer's balance sits in receivables.", "Insurance Claims")
bullet("company/insurance bulk accounts with agreed discounts; their invoices flow to AR like any customer.", "Corporate Accounts")
shot("h12_insurance.png", "Fig 20. Insurance claims pipeline with the patient's share computed from coverage.")
check("Open a warranty ticket + an insurance claim on training data — then watch the insurer's receivable and the service income lines.")
pagebreak()

# ============================================================ CH 10
doc.add_heading("10. Assets & people (HR, payroll, commissions)", level=1)
narr("Assets and people are the fixed side of the shop. The edger on the floor and the "
     "optometrist on the chair both cost money every month — the register and payroll make "
     "those costs visible and controlled.")
doc.add_heading("10.1 Fixed assets", level=2)
shot("h13_assets.png", "Fig 21. Asset Register: cost, shop, depreciation profile; Run depreciation / Maintain / Dispose.")
step(1, "Asset Types: define categories with depreciation profiles (straight-line %, useful life) — phoropters, edgers, furniture, IT.")
step(2, "Asset Register → add asset (type, cost, shop, date). Then Run depreciation (posts monthly expense), Maintain (service visit with cost), Dispose (sell/scrap with gain/loss).")
check("After depreciating: P&L depreciation line grows; Balance Sheet shows net book value = cost − accumulated.")
doc.add_heading("10.2 HR core", level=2)
shot("h14_hr.png", "Fig 22. HR Management: leave requests, attendance, staff loans, documents with expiry, EOSB accrual.")
step(1, "Staff: employees with role, shop, salary, commission plan (margin % on sales) and documents.")
step(2, "HR Management: leave requests (staff apply → manager decides; entitlement balances per year), attendance log, staff loans (EMI tracking), documents (Iqama/passport/certificates with expiry — feeds the Compliance Register), EOSB accrual.")
doc.add_heading("10.3 Payroll & incentives", level=2)
shot("h15_payroll.png", "Fig 23. Payroll: run the month — salaries + commissions − loans − advances → printable payslips and the journal.")
step(1, "Payroll → Run payroll for the month: salaries + commissions − loans − advances → payslips and the journal (Dr salary expense · Cr bank · Cr deductions).")
step(2, "Freelancers: external promoters on sale-value % — Payout settles what you owe them.")
step(3, "Staff → Pay commissions: settle earned commissions (from Staff Productivity).")
check("After a payroll run + commission payout: P&L payroll/commission expense; advances/loans receivable reduced; trial balance 0.00.")
pagebreak()

# ============================================================ CH 11
doc.add_heading("11. Multi-shop — transfers, sync, franchise, governance", level=1)
narr("Run the chain, not just a shop. Each branch keeps its own database and pushes its "
     "changes to HQ; HQ folds them in with conflict rules and publishes the masters back out "
     "to every branch. This chapter is the one that makes the whole thing scale.")
doc.add_heading("11.1 The Sync Console — shop side (one-to-one)", level=2)
shot("crop_sync_shop.png", "Fig 24. Shop Sync Console: central URL + shop ID, pending outbox, and Run sync now (push + pull).")
step(1, "On the shop node, make a change (edit a customer, take a sale).")
step(2, "Press Run sync now — the outbox drains; every change appears in HQ's Recent merge activity as applied.")
bullet("documents (sales, GRNs, journals, backorders) replay idempotently — safe to retry after outages.", "Append-only")
bullet("shop-owned masters (customers, serials, assets, staff) merge last-writer-wins; older updates are ignored and logged as 'LWW: older update ignored'.", "LWW masters")
bullet("shop attempts to change HQ-owned masters (products, prices, accounts, users) are rejected and logged for review — one pricing authority.", "HQ wins")
doc.add_heading("11.2 The Sync Console — HQ side (one-to-many fan-out)", level=2)
shot("crop_sync_fanout2.png", "Fig 25. HQ fan-out simulator: Run fan-out check lists per shop what the next pull would deliver (and what a fresh shop bootstraps).")
step(1, "On the HQ node open the Sync Console: every registered branch with its token is listed.")
step(2, "Change a price at HQ (Products & Prices), then press Run fan-out check — every shop is lined up to receive products ×1 on its next sync.")
check("Read the 'What HQ propagates after a shop pushes' table: what fans out to all shops (prices, masters, staff), what stays local (each shop's stock ledger and customers), and what moves deliberately (HQ-approved transfers). That table IS the sync policy.")
doc.add_heading("11.3 Transfers, franchise & governance", level=2)
shot("h16_shops.png", "Fig 26. Shops: the network dashboard — every branch with manager and per-shop performance.")
bullet("HQ sends stock: create transfer → receiving shop confirms → in-transit clears into that shop's stock.", "Transfers")
bullet("royalty % + fixed monthly fee computed on franchise sales, billed as a payable.", "Franchise & Royalties")
bullet("approval rules (e.g. expenses over 1,000 need manager) route documents to deciders; approve/reject with reasons; everything auditable.", "Approvals")
bullet("assign, track, close.", "Tasks & Follow-ups")
bullet("every record change, who and when, plus the backup download.", "Audit Trail")
pagebreak()

# ============================================================ CH 12
doc.add_heading("12. Growth — camps, campaigns, subscriptions, AI recommendations", level=1)
narr("The marketing & engagement toolbox: find new eyes (camps), bring them back (recalls, "
     "birthdays, subscriptions), and give the counter a data-driven nudge (AI recommendations).")
bullet("new camp (name, venue, dates, target) → Add leads from screening days → Convert when they visit (linked to the camp for ROI).", "Eye Camps")
bullet("date-ranged discount campaigns (e.g. 'Ramadan 15% on sunglasses'); apply at POS.", "Promotions")
bullet("templates (SMS/WhatsApp), segments, full message log; Feedback captures ratings; Referrals reward customers who bring friends (reward → loyalty points); Birthdays lists today's birthday customers.", "Messages & CRM")
bullet("sell a 6/12-month lens plan (auto-reminder of the next pack); active → paused → ended.", "CL Subscriptions")
doc.add_heading("12.1 AI Sales Recommendations", level=2)
kbox("What it is: a transparent rule + similarity engine (not a black box) that reads the "
     "customer's latest eye exam (sphere/cylinder powers), age, past purchases (brand affinity), "
     "loyalty tier and the budget you enter, then scores every product with human-readable "
     "reasons: 'age 40+ progressive benefit', 'high prescription → high-index lens', "
     "'screen-use blue filter', 'previous brand affinity', 'within budget', "
     "'platinum tier premium pick'.")
step(1, "Open Growth → AI Recommendations, pick a customer (+ optional budget), walk the customer through the top 3.")
step(2, "It integrates with Photo Try-On and the 3D Glasses Studio: show the recommended frame on their photo or in 3D before they decide.")
step(3, "The same engine powers the customer portal (/shop): catalogue pages and online appointment booking, which lands in Appointments.")
check("Run a camp → convert 2 leads → sell one of them using AI Recommendations + try-on — then see the whole journey on the funnel.")
pagebreak()

# ============================================================ CH 13
doc.add_heading("13. Administration — products, users, audit, backup", level=1)
narr("Administration is small but mighty: the product catalogue is the single source of truth "
     "for prices chain-wide, users define who can do what, and the audit trail answers "
     "'who changed this?' months later.")
shot("h17_products.png", "Fig 27. Products & Prices: kind, brand, cost, price, tax code, HSN; price changes are versioned.")
shot("h18_users.png", "Fig 28. User Accounts: create staff logins per role, force password change on first login, deactivate leavers.")
bullet("create/edit products (kind: frame / sunglass / lens / contact lens / solution / accessory / service; cost, price, tax code, brand, category, HSN, barcode). Every price change is versioned in the price-change audit trail.", "Products & Prices")
bullet("the spine every posting lands on; CSV import skips existing codes; a reset never touches it.", "Chart of Accounts")
bullet("codes, settings and the GST return.", "Taxes")
bullet("create staff logins with a role (admin/manager/accountant/optometrist/technician/cashier), reset passwords, deactivate. First login forces a password change.", "Users & Roles")
bullet("consulting optometrists for exams and appointments.", "Doctors")
bullet("vendor master with balances.", "Suppliers")
bullet("every record change, who and when; the SQLite file is downloadable — schedule regular backups.", "Audit & Backup")
bullet("year rollover and opening balances.", "Financial Years")
doc.add_heading("13.1 Role matrix", level=2)
table(["Area", "admin", "manager", "cashier", "Other roles"],
      [["POS & sales", "✓", "✓", "✓ (till only)", "optometrist ✓ · accountant/technician ✗"],
       ["Customers & clinic", "✓", "✓", "customers only", "optometrist/technician: exams, Rx"],
       ["Stock & purchasing", "✓", "✓", "✗", "✗"],
       ["Accounting & GL", "✓", "reports only", "✗", "accountant: full GL, AP/AR, statements, payroll"],
       ["HR & payroll", "✓", "staff & HR-lite", "✗", "accountant: payroll · hr: HR"],
       ["Assets, franchise, sync", "✓", "✗", "✗", "✗"],
       ["Reports & growth", "✓", "✓", "try-on/3D only", "accountant: reports & builder"],
       ["Training Data", "✓", "✓", "✗", "✗"],
       ["Users, audit, backup", "✓", "✗", "✗", "✗"]])
doc.add_heading("13.2 Document flows & journal effects (appendix)", level=2)
kbox("SELL:  QTN → SO(+deposit) → Deliver&Invoice(SI) → receipt → (CN on return)\n"
     "BUY:   Reorder → PO → GRN(stock↑, input VAT) → PI(payable) → payment\n"
     "CASH:  shift(float) → sales → close(count, over/short) → cash book\n"
     "PETTY: float → top-up → spends → expense lines\n"
     "CLINIC: appointment → exam → Rx/recall → (CL fit) → recommendation → sale\n"
     "AFTER: warranty → ticket/claim → lab job → delivered")
table(["Document", "Debit", "Credit"],
      [["Cash POS sale", "Cash · COGS", "Sales revenue · VAT · Stock"],
       ["Credit sale (SI)", "Accounts receivable · COGS", "Sales revenue · VAT · Stock"],
       ["Customer deposit", "Cash", "Customer advances (liability)"],
       ["Credit note (return)", "Sales returns · VAT", "AR/Cash · Stock"],
       ["GRN (goods in)", "Stock (net) · Input VAT", "GRN clearing"],
       ["Supplier invoice (PI)", "GRN clearing", "Accounts payable"],
       ["AP payment", "Accounts payable", "Cash/Bank"],
       ["Expense", "Expense account (+cost center)", "Cash/Bank/Payable"],
       ["Depreciation", "Depreciation expense", "Accumulated depreciation"],
       ["Payroll", "Salary expense", "Bank · loans/advances · deductions"]])

os.makedirs(os.path.dirname(OUT), exist_ok=True)
doc.save(OUT)
print("saved:", OUT, os.path.getsize(OUT), "bytes")
