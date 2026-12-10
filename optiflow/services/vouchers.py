"""Vouchers: formal cash/bank documents (receipt, payment, contra).

A voucher is a document header plus the journal entry it posts. The journal
lines (dr cash/bank vs counter-accounts) are written by the accounting engine,
so registers and detail views stay consistent with the ledger by construction.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (Account, Customer, JournalEntry, JournalLine,
                      PurchaseInvoice, Sale, Supplier, Voucher)
from . import accounting, fiscal
from .sync_capture import capture, txn
from .finance import next_number

CASH_ACC = "1100"    # Cash on Hand
BANK_ACC = "1120"    # Bank - Operating Account
CARD_ACC = "1110"    # Card Clearing / UPI wallet

MODE_ACC = {"cash": CASH_ACC, "bank": BANK_ACC,
            "upi": CARD_ACC, "wallet": CARD_ACC, "card": CARD_ACC}

KIND_PREFIX = {"receipt": "RCT", "payment": "PMT", "contra": "CNV"}


def counter_accounts(session: Session) -> list[Account]:
    """Accounts a voucher can use on the side opposite the cash movement."""
    codes = ["1200", "1205",                      # AR
             "2100", "2140",                      # AP, deposits
             "1450", "2200",                      # GST input/output
             "1250", "1255",                      # staff/supplier advances
             "4100", "4200", "4300", "4400", "4500",  # income
             "5100", "5200", "5300", "5400", "5500",  # opex blocks
             "6100", "6110", "6130", "6250", "6450", "6500", "6700"]
    return session.execute(
        select(Account).where(Account.code.in_(codes))
        .order_by(Account.code)).scalars().all()


def create_voucher(
    session: Session, *, shop_id: int, kind: str, mode: str,
    amount: float, counter_lines: list[dict], user_id: int | None = None,
    party_type: str = "", party_id: int | None = None,
    to_mode: str | None = None, ref_type: str = "", ref_id: int | None = None,
    note: str = "", when: datetime | None = None,
) -> Voucher:
    """counter_lines: [{account: '1200', amount: 100}] -- the side opposite the
    cash/bank movement (credit for receipts, debit for payments). For contra,
    to_mode is the receiving mode; counter_lines are ignored.
    """
    if kind not in KIND_PREFIX:
        raise ValueError("kind must be receipt, payment or contra")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("voucher amount must be positive")
    if mode not in MODE_ACC:
        raise ValueError("mode must be cash, bank, upi or card")
    if to_mode and kind != "contra":
        raise ValueError("to_mode applies only to contra vouchers")
    when = when or datetime.utcnow()
    fiscal.ensure_open(session, when)
    with txn() as t:
        if kind == "contra":
            if not to_mode or to_mode not in MODE_ACC or to_mode == mode:
                raise ValueError("contra needs a different target mode")
            from_acc, to_acc = MODE_ACC[mode], MODE_ACC[to_mode]
            je_lines = [(to_acc, amount, 0), (from_acc, 0, amount)]
        else:
            if not counter_lines:
                raise ValueError("need at least one counter account")
            cash_acc = MODE_ACC[mode]
            je_lines = []
            total = 0.0
            auto: list[str] = []
            for cl in counter_lines:
                amt = round(float(cl.get("amount", 0)), 2)
                if str(cl.get("account", "")).strip() and amt <= 0:
                    auto.append(str(cl["account"]))   # autofill later
                    continue
                total = round(total + amt, 2)
                if kind == "receipt":
                    je_lines.append((str(cl["account"]), 0, amt))   # cr side
                else:
                    je_lines.append((str(cl["account"]), amt, 0))   # dr side
            # zero-amount counter lines split the remaining amount evenly
            # (last one absorbs rounding cents)
            if auto:
                rest = round(amount - total, 2)
                if rest < -0.01:
                    raise ValueError("counter lines exceed the voucher amount")
                share = round(rest / len(auto), 2)
                for i, acc in enumerate(auto):
                    part = share if i < len(auto) - 1 else round(rest - share * (len(auto) - 1), 2)
                    total = round(total + part, 2)
                    if kind == "receipt":
                        je_lines.append((acc, 0, part))
                    else:
                        je_lines.append((acc, part, 0))
            if abs(total - amount) > 0.01:
                raise ValueError("counter lines must sum to the voucher amount")
            if kind == "receipt":
                je_lines.insert(0, (cash_acc, amount, 0))
            else:
                je_lines.append((cash_acc, 0, amount))
        v = Voucher(
            number=next_number(session, Voucher, KIND_PREFIX[kind]),
            kind=kind, mode=mode, to_mode=to_mode,
            party_type=party_type, party_id=party_id, amount=amount,
            ref_type=ref_type, ref_id=ref_id, note=note,
            voucher_date=when, shop_id=shop_id, created_by=user_id,
            created_at=when,
        )
        session.add(v)
        session.flush()
        accounting.post(
            session,
            f"{kind.title()} voucher {v.number}: {note}" if note
            else f"{kind.title()} voucher {v.number}",
            je_lines, source="voucher", ref_type="voucher", ref_id=v.id,
            ref_uuid=v.uuid, shop_id=shop_id, date=when, user_id=user_id or 0,
        )
        capture(session, v, "insert", t)
    return v


def voucher_lines(session: Session, voucher: Voucher) -> list[tuple]:
    """[(account_code, account_name, debit, credit)] for the voucher's JE."""
    entry = session.execute(
        select(JournalEntry)
        .where(JournalEntry.ref_type == "voucher",
               JournalEntry.ref_id == voucher.id)
        .limit(1)).scalars().first()
    if not entry:
        return []
    rows = session.execute(
        select(JournalLine, Account)
        .join(Account, JournalLine.account_id == Account.id)
        .where(JournalLine.entry_id == entry.id)
        .order_by(JournalLine.id)).all()
    return [(a.code, a.name, float(l.debit), float(l.credit)) for l, a in rows]


def party_name(session: Session, v: Voucher) -> str:
    if not v.party_id:
        return "-"
    if v.party_type == "supplier":
        s = session.get(Supplier, v.party_id)
        return s.name if s else "-"
    c = session.get(Customer, v.party_id)
    return c.name if c else "-"


def linked_ref(session: Session, v: Voucher) -> str:
    """Label of the linked document (sale / supplier invoice), if any."""
    if v.ref_type == "sale" and v.ref_id:
        sale = session.get(Sale, v.ref_id)
        if sale:
            return sale.number
    if v.ref_type == "purchase_invoice" and v.ref_id:
        inv = session.get(PurchaseInvoice, v.ref_id)
        if inv:
            return inv.number
    return ""
