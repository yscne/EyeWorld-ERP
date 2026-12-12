"""Tax & HSN by item category, and the branches' GSTINs (admin only)."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import Category, Product, Shop, TaxSettings
from ..services import tax_categories as tc
from ..services.sync_capture import capture, txn
from ..web import redirect, render

router = APIRouter()
PATH = "/tax-categories"


def _admin(user) -> None:
    if user.role != "admin":
        raise HTTPException(403, "Only an admin can change tax and HSN numbers")


def _back(ok: str = "", error: str = "", at: str = ""):
    msg = f"error={quote(error)}" if error else f"ok={quote(ok)}"
    return redirect(f"{PATH}?{msg}{at}")


@router.get(PATH)
def tax_categories(request: Request, user=Depends(auth.require_user),
                   db: Session = Depends(get_main_session)):
    _admin(user)
    look = tc.Lookup(db)
    counts = dict(db.execute(select(Product.category_id, func.count(Product.id))
                             .group_by(Product.category_id)).all())
    loose = db.execute(select(Product).where(Product.category_id.is_(None))
                       .order_by(Product.name).limit(100)).scalars().all()
    return render(request, "tax_categories.html", {
        "user": user, "cats": look.cats, "rates": tc.rates(db), "kinds": tc.KINDS, "hints": tc.HINTS,
        "counts": counts, "off": tc.off_rate(db, look), "digits": tc.hsn_digits(db),
        "loose": [{"p": p, "guess": look.category(p)} for p in loose], "loose_total": counts.get(None, 0),
        "shops": db.execute(select(Shop).where(Shop.active == True)  # noqa: E712
                            .order_by(Shop.code)).scalars().all(),
        "page_title": "Tax & HSN by Category"})


def _read(form, key: str, cat: Category, rate_ids: set[int]) -> None:
    """One category row of the form onto the category."""
    name = " ".join(str(form.get(f"name_{key}") or "").split())[:80]
    if not name:
        raise ValueError("every category needs a name")
    kind = str(form.get(f"kind_{key}") or "")
    if kind not in tc.KINDS:
        raise ValueError(f"pick what kind of item {name} is")
    hsn = tc.check_hsn(form.get(f"hsn_{key}"))
    if not hsn:
        raise ValueError(f"{name} needs an HSN or SAC code")
    rate = str(form.get(f"rate_{key}") or "")
    if not rate.isdigit() or int(rate) not in rate_ids:
        raise ValueError(f"pick the GST rate of {name}")
    cat.name, cat.kind, cat.hsn_code, cat.tax_rate_id = name, kind, hsn, int(rate)
    cat.has_power = form.get(f"power_{key}") == "on"


@router.post(PATH)
async def tax_categories_save(request: Request, user=Depends(auth.require_user),
                              db: Session = Depends(get_main_session)):
    _admin(user)
    form = await request.form()
    cats = db.execute(select(Category)).scalars().all()
    rate_ids = {r.id for r in tc.rates(db)}
    digits = 6 if form.get("digits") == "6" else 4
    try:
        with txn() as t:
            ts = db.execute(select(TaxSettings).limit(1)).scalar_one_or_none()
            if ts is None:
                ts = TaxSettings()
                db.add(ts)
            ts.hsn_digits = digits
            changed, old, was = [], tc.Lookup(db), {}
            for cat in cats:
                if f"name_{cat.id}" not in form:
                    continue
                was[cat.id] = old.tax(cat)
                _read(form, str(cat.id), cat, rate_ids)
                cat.active = form.get(f"active_{cat.id}") == "on"
                changed.append(cat)
            if str(form.get("name_new") or "").strip():
                cat = Category(name="", active=True, sort=max([c.sort or 0 for c in cats] + [0]) + 10)
                _read(form, "new", cat, rate_ids)
                db.add(cat)
                changed.append(cat)
            names = [c.name.lower() for c in [*cats, *(c for c in changed if c not in cats)]]
            twice = next((n for n in names if names.count(n) > 1), None)
            if twice:
                raise ValueError(f"there are two categories called {twice}")
            db.flush()
            look = tc.Lookup(db)
            moved = 0
            for cat in changed:
                capture(db, cat, "update" if cat in cats else "insert", t)
                moved += tc.apply_rate(db, cat, look, t, was=was.get(cat.id),
                                       every=form.get(f"apply_{cat.id}") == "on")
    except ValueError as e:
        db.rollback()
        return _back(error=str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    return _back("Saved." + (f" {moved} product{'s now have' if moved != 1 else ' now has'} a new GST rate." if moved else ""))


@router.post(PATH + "/products")
async def tax_categories_products(request: Request, user=Depends(auth.require_user),
                                  db: Session = Depends(get_main_session)):
    """Put products that have no category into one, with its GST rate."""
    _admin(user)
    form = await request.form()
    look, n = tc.Lookup(db), 0
    with txn() as t:
        for key, val in form.items():
            if not key.startswith("cat_") or not str(val).isdigit():
                continue
            p, cat = db.get(Product, int(key[4:])), look.by_id.get(int(val))
            if p and cat:
                tc.set_category(db, p, cat, look, t)
                n += 1
    db.commit()
    return _back(f"{n} product{'s' if n != 1 else ''} placed in a category.")


@router.post(PATH + "/gstin")
async def tax_gstins(request: Request, user=Depends(auth.require_user),
                     db: Session = Depends(get_main_session)):
    """The GST number each branch prints on its bills."""
    _admin(user)
    form = await request.form()
    try:
        with txn() as t:
            for shop in db.execute(select(Shop)).scalars():
                if f"gstin_{shop.id}" not in form:
                    continue
                code = "".join(str(form.get(f"gstin_{shop.id}") or "").split()).upper()
                if code and (len(code) != 15 or not code.isalnum()):
                    raise ValueError(f"the GSTIN of {shop.name} must have 15 letters and digits")
                state = str(form.get(f"state_{shop.id}") or "").strip()[:40] or shop.state
                if (code, state) != (shop.gstin or "", shop.state):
                    shop.gstin, shop.state = code, state
                    capture(db, shop, "update", t)
    except ValueError as e:
        db.rollback()
        return _back(error=str(e)[:1].upper() + str(e)[1:] + ".")
    db.commit()
    return _back("GST numbers saved.")
