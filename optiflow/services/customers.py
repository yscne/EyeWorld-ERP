"""Customer lookup and quick registration from transaction screens."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from ..models import Customer, Patient
from . import shop_scope
from .numbering import next_mrd
from .sync_capture import capture, txn

RELATIONS = {"self": "Account holder", "spouse": "Spouse", "child": "Child",
             "parent": "Parent", "other": "Other"}
WALK_IN = {"walk-in customer", "walk-in / cash"}   # shared records for sales without a name
GENDERS = {"": "", "m": "Male", "f": "Female", "o": "Other"}


def digits_of(raw: str) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())


def _phone_digits():
    """Customer.phone with punctuation stripped (older rows keep + - and spaces)."""
    col = Customer.phone
    for ch in (" ", "-", "+", "(", ")"):
        col = func.replace(col, ch, "")
    return col


def _phone_match(digits: str):
    """The same number, with or without its country code: the last ten digits
    decide once ten or more are typed."""
    if len(digits) >= 10:
        return func.substr(_phone_digits(), -10) == digits[-10:]
    return _phone_digits() == digits


SEARCH_MOST = 100   # rows a search list shows; static/js/cust-find.js says so when it is reached


def _has_words(col, q: str):
    """Every typed word is somewhere in the name, in any order."""
    return and_(*(col.icontains(w, autoescape=True) for w in q.split()))


def _best_first(col, q: str):
    """Names starting with what was typed, then a later name starting with it, then the rest."""
    q = " ".join(q.split())
    return case((col.istartswith(q, autoescape=True), 0), (col.icontains(" " + q, autoescape=True), 1),
                (_has_words(col, q), 2), else_=3)


def matches(q: str):
    """Condition on Customer: the account's name or phone, or the name or MRD
    number of anyone on it."""
    q = (q or "").strip()
    conds = [_has_words(Customer.name, q),
             Customer.id.in_(select(Patient.customer_id).where(or_(
                 and_(Patient.mrd_no != "", Patient.mrd_no.icontains(q, autoescape=True)),
                 and_(Patient.active == True, _has_words(Patient.name, q)))))]  # noqa: E712
    digits = digits_of(q)
    if len(digits) >= 3:
        conds.append(_phone_digits().contains(digits[-10:]))
    return or_(*conds)


def search(db: Session, q: str, limit: int = SEARCH_MOST) -> list[Customer]:
    q = (q or "").strip()
    if not q:
        return []
    shop_scope.look_up(db, q)
    return list(db.execute(
        select(Customer).where(Customer.active == True, matches(q))  # noqa: E712
        .order_by(_best_first(Customer.name, q), func.lower(Customer.name), Customer.id).limit(limit)).scalars())


def found_people(db: Session, rows: list[Customer], q: str) -> dict[int, list[str]]:
    """For accounts found by someone else on them: who that is (customer id -> names)."""
    q = (q or "").strip()
    names = {c.id: (c.name or "").lower() for c in rows}
    out: dict[int, list[str]] = {}
    if q and names:
        for cid, name in db.execute(
                select(Patient.customer_id, Patient.name)
                .where(Patient.customer_id.in_(names), Patient.active == True, Patient.relation != "self",  # noqa: E712
                       or_(_has_words(Patient.name, q), and_(Patient.mrd_no != "", Patient.mrd_no.icontains(q, autoescape=True))))
                .order_by(Patient.id)):
            if name.lower() != names[cid]:
                out.setdefault(cid, []).append(name)
    return out


def find_or_create(db: Session, *, name: str, phone: str, place: str = "",
                   birth_date: datetime | None = None, gender: str = "") -> Customer | None:
    """Customer for a typed name/phone: an existing one when the phone is already
    on file, otherwise a new record with only the typed details filled in.
    Returns None when both are blank (anonymous walk-in)."""
    name = " ".join(str(name or "").split())[:120]
    place = " ".join(str(place or "").split())[:80]
    digits = digits_of(phone)
    if str(phone or "").strip() and not (7 <= len(digits) <= 15):
        raise ValueError("phone looks invalid — enter 7–15 digits")
    if digits:
        existing = db.execute(select(Customer).where(_phone_match(digits))
                              .order_by(Customer.active.desc(), Customer.id)).scalars().first()
        if existing:
            set_place(db, existing, place)
            return existing
    if not name and not digits:
        return None
    if not digits:
        raise ValueError("a new customer needs their phone number")
    try:
        need_details(gender=gender, place=place)
    except ValueError as e:
        raise ValueError(f"{digits} is not on file yet: use “+ New customer” to add them. ({e})")
    return quick_create(db, phone=digits, name=name or f"Walk-in {digits[-4:]}", birth_date=birth_date,
                        gender=gender, place=place)


def set_place(db: Session, cust: Customer, place: str) -> None:
    """Store the place typed on an order when it differs from the one on file."""
    place = " ".join(str(place or "").split())[:80]
    if cust is None or not place or place == (cust.place or ""):
        return
    with txn() as t:
        cust.place = place
        capture(db, cust, "update", t)


def find_by_phone(db: Session, phone: str) -> Customer | None:
    digits = digits_of(phone)
    if not digits:
        return None
    return db.execute(select(Customer).where(_phone_match(digits))
                      .order_by(Customer.active.desc(), Customer.id)).scalars().first()


def search_patients(db: Session, q: str, *, by: str = "any", limit: int = SEARCH_MOST) -> list[dict]:
    """People (not accounts) for a phone number, name or MRD number, each with
    the account they are on. by is "phone", "mrd", "name" or "any"."""
    q = (q or "").strip()
    if len(q) < 2:
        return []
    shop_scope.look_up(db, q)
    digits = digits_of(q)
    conds = []
    if by in ("mrd", "any"):
        conds.append(Patient.mrd_no.icontains(q, autoescape=True))
        if digits and by == "mrd":  # "123" finds MRD-000123
            conds.append(Patient.mrd_no.endswith(digits.zfill(6)[-6:]))
    if by in ("phone", "any") and len(digits) >= 3:
        conds.append(_phone_digits().contains(digits[-10:]))
    if by in ("name", "any"):
        conds += [_has_words(Patient.name, q), _has_words(Customer.name, q)]
    if not conds:
        return []
    rows = db.execute(select(Patient, Customer).join(Customer, Customer.id == Patient.customer_id)
                      .where(Patient.active == True, Customer.active == True, or_(*conds))  # noqa: E712
                      .order_by(*([_best_first(Patient.name, q), func.lower(Patient.name)] if by == "name" else []),
                                Customer.id, Patient.relation != "self", Patient.id).limit(limit)).all()
    return [{**patient_dict(p), "customer_id": c.id, "holder": c.name, "phone": c.phone,
             "place": c.place} for p, c in rows]


def age_years(birth: datetime | None, ref: datetime | None = None) -> int | None:
    if not birth:
        return None
    today = ref or datetime.utcnow()
    return max(0, today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day)))


def patient_dict(p: Patient) -> dict:
    return {"id": p.id, "mrd": p.mrd_no, "name": p.name, "relation": p.relation,
            "relation_label": RELATIONS.get(p.relation, p.relation),
            "dob": p.birth_date.strftime("%Y-%m-%d") if p.birth_date else "",
            "age": age_years(p.birth_date), "gender": p.gender}


def patients_of(db: Session, customer_id: int) -> list[Patient]:
    """Everyone on the account, the holder first."""
    rows = db.execute(select(Patient).where(Patient.customer_id == customer_id,
                                            Patient.active == True)  # noqa: E712
                      .order_by(Patient.id)).scalars().all()
    return sorted(rows, key=lambda p: p.relation != "self")


def holder_entry(db: Session, cust: Customer) -> dict:
    """The account holder as a patient row; id 0 until they are saved as one."""
    own = next((p for p in patients_of(db, cust.id) if p.relation == "self"), None)
    if own:
        return patient_dict(own)
    return {"id": 0, "mrd": "", "name": cust.name, "relation": "self", "relation_label": RELATIONS["self"],
            "dob": cust.birth_date.strftime("%Y-%m-%d") if cust.birth_date else "",
            "age": age_years(cust.birth_date), "gender": ""}


def patient_list(db: Session, cust: Customer) -> list[dict]:
    others = [patient_dict(p) for p in patients_of(db, cust.id) if p.relation != "self"]
    return [holder_entry(db, cust)] + others


def _clean_name(raw) -> str:
    return " ".join(str(raw or "").split())[:120]


def known_places(db: Session, limit: int = 300) -> list[str]:
    """Places already on file, most used first, to pick instead of typing."""
    return list(db.execute(select(Customer.place).where(Customer.place != "").group_by(Customer.place)
                           .order_by(func.count().desc()).limit(limit)).scalars())


def need_details(*, gender: str = "", place: str | None = None) -> None:
    """A new patient needs a gender, and their account a place (place=None when
    the account already has one or it is not asked). Date of birth is optional."""
    missing = [what for what, ok in (("gender", gender in GENDERS and gender),
                                     ("place", place is None or str(place).strip())) if not ok]
    if missing:
        raise ValueError("enter the patient's " + " and ".join(missing))


def add_patient(db: Session, cust: Customer, *, name: str, relation: str = "other",
                birth_date: datetime | None = None, gender: str = "", required: bool = True) -> Patient:
    """A new person on the account, with their MRD number. required=False only
    for the holder's own row made up from an account already on file."""
    name = _clean_name(name)
    if not name:
        raise ValueError("enter the patient's name")
    if required:
        need_details(gender=gender)
    relation = relation if relation in RELATIONS else "other"
    if relation == "self":
        if any(p.relation == "self" for p in patients_of(db, cust.id)):
            raise ValueError("this account already has its account holder")
    if birth_date and birth_date > datetime.utcnow():
        raise ValueError("date of birth cannot be in the future")
    p = Patient(customer_id=cust.id, name=name, relation=relation,
                birth_date=birth_date, gender=gender if gender in GENDERS else "",
                mrd_no=next_mrd(db))
    with txn() as t:
        db.add(p)
        db.flush()
        capture(db, p, "insert", t)
    return p


def holder_patient(db: Session, cust: Customer) -> Patient:
    """The account holder's patient row, made from the customer when missing."""
    own = next((p for p in patients_of(db, cust.id) if p.relation == "self"), None)
    return own or add_patient(db, cust, name=cust.name, relation="self",
                              birth_date=cust.birth_date, required=False)


def resolve_patient(db: Session, cust: Customer | None, raw) -> Patient | None:
    """Patient picked on a form: "" none, "0" the account holder, else an id
    that must belong to this customer."""
    raw = str(raw if raw is not None else "").strip()
    if not raw or not cust:
        return None
    if raw == "0":
        return holder_patient(db, cust)
    if not raw.isdigit():
        raise ValueError("pick the patient again")
    p = db.get(Patient, int(raw))
    if not p or p.customer_id != cust.id:
        raise ValueError("that patient is on a different account")
    return p


def quick_create(db: Session, *, phone: str, name: str, birth_date: datetime | None = None,
                 gender: str = "", place: str = "", email: str = "", holder_is_patient: bool = True) -> Customer:
    """New account typed in from a sales screen, with its holder as a patient.
    Refuses a phone number that is already on file. holder_is_patient=False
    when the account is opened for someone else on it (the holder's own gender
    is then not asked)."""
    from .india import state_for_place
    name = _clean_name(name)
    digits = digits_of(phone)
    if not (7 <= len(digits) <= 15):
        raise ValueError("enter a phone number with 7 to 15 digits")
    if not name:
        raise ValueError("enter the account name")
    dup = find_by_phone(db, digits)
    if dup:
        raise ValueError(f"this phone number is already on file for {dup.name}")
    if birth_date and birth_date > datetime.utcnow():
        raise ValueError("date of birth cannot be in the future")
    place = " ".join(str(place or "").split())[:80]
    if holder_is_patient:
        need_details(gender=gender, place=place)
    elif not place:
        raise ValueError("enter the place")
    cust = Customer(name=name, phone=digits, birth_date=birth_date,
                    place=place, email=str(email or "").strip()[:120],
                    state=state_for_place(place, "Kerala"))
    with txn() as t:
        db.add(cust)
        db.flush()
        cust.code = f"C{cust.id:05d}"
        capture(db, cust, "insert", t)
        add_patient(db, cust, name=name, relation="self", birth_date=birth_date, gender=gender,
                    required=holder_is_patient)
    return cust
