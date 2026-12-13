"""System screens: settings, role->screen access matrix, data portability.

All admin-only. Everything here writes config.yaml or the access_rules table
— no restarts required (config reloads on save; access rules refresh their
cache immediately).
"""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import auth
from ..db import get_main_session
from ..models import AccessRule
from ..services import access as access_svc
from ..services import company as company_svc
from ..services import porting
from ..templates_ctx import NAV_ITEMS, SIDEBAR, SIDEBAR_SECTIONS, iter_items
from ..web import redirect, render

router = APIRouter()

ROLES = ["head_office", "manager", "accountant", "hr_officer", "optometrist",
         "technician", "cashier"]

COMPANY_FIELDS = [
    ("legal_name", "Legal name (registered)"),
    ("trade_name", "Trade name (on signboards)"),
    ("tagline", "Tagline"),
    ("address_line1", "Address line 1"),
    ("address_line2", "Address line 2"),
    ("city", "City"),
    ("state", "State"),
    ("pincode", "PIN code"),
    ("country", "Country"),
    ("phone", "Phone (primary)"),
    ("phone2", "Phone (secondary)"),
    ("whatsapp", "WhatsApp number"),
    ("email", "Email"),
    ("website", "Website"),
    ("gstin", "GSTIN"),
    ("pan", "PAN"),
    ("cin", "CIN"),
    ("drug_licence", "Licence no. (if any)"),
    ("bank_name", "Bank name"),
    ("bank_account", "Bank account no."),
    ("bank_ifsc", "IFSC code"),
    ("bank_branch", "Bank branch"),
    ("upi", "UPI ID"),
    ("registered_hq", "Head office line (printed under the name)"),
    ("invoice_terms", "Invoice terms & conditions"),
    ("invoice_note", "Invoice footer note"),
    ("adaptation_window_days", "Days after delivery for free rechecks and remakes"),
]

# Report families whose default print audience is configurable. The key is
# matched as a substring of the report title (company.default_audience).
DEFAULT_REPORTS = [
    ("invoice", "Tax Invoice / Receipt"),
    ("quotation", "Quotation / Sales Order"),
    ("purchase invoice", "Purchase Invoice"),
    ("purchase order", "Purchase Order"),
    ("profit", "Profit & Loss"),
    ("balance sheet", "Balance Sheet"),
    ("trial balance", "Trial Balance"),
    ("day book", "Day Book"),
    ("cash book", "Cash Book"),
    ("general ledger", "General Ledger"),
    ("ageing", "Ageing (AR/AP)"),
    ("gst", "GST / Tax reports"),
]


def _require_admin(user=Depends(auth.require_user)) -> object:
    if user.role != "admin":
        raise HTTPException(403, "Only administrators can open System screens")
    return user


# ------------------------------------------------------------------ settings
@router.get("/settings")
def settings_page(request: Request, user=Depends(_require_admin),
                 saved: int = 0):
    c = company_svc.company()
    cfg = _raw_cfg()
    app = cfg.get("app") or {}
    raw_defaults = (cfg.get("report_layouts") or {}).get("defaults") or {}
    report_defaults = {key: company_svc.default_audience(key)
                       for key, _label in DEFAULT_REPORTS}
    return render(request, "settings.html", {
        "user": user, "c": c, "app": app,
        "company_fields": COMPANY_FIELDS,
        "audiences": company_svc.AUDIENCES,
        "layouts": {a: company_svc.report_layout(a) for a in company_svc.AUDIENCES},
        "layout_bools": sorted(company_svc.BOOL_KEYS),
        "default_reports": DEFAULT_REPORTS,
        "report_defaults": {**report_defaults, **raw_defaults},
        "saved": bool(saved),
        "config_path": str(_config_path()),
        "page_title": "Settings",
    })


@router.post("/settings")
async def settings_save(request: Request, user=Depends(_require_admin)):
    form = await request.form()
    keys = set(form.keys())
    updates: dict = {"company": {}, "report_layouts": {}, "app": {}}
    for key, _label in COMPANY_FIELDS:
        name = "company_" + key
        if name in keys:
            updates["company"][key] = str(form.get(name, "") or "").strip()
    if "app_name" in keys:  # app identity block present in the submission
        updates["app"]["name"] = str(form.get("app_name", "") or "").strip() or "OptiFlow"
        updates["app"]["logo"] = str(form.get("app_logo", "") or "").strip()
        updates["app"]["tagline"] = str(form.get("app_tagline", "") or "").strip()
    # report layouts: only audiences actually submitted (checkboxes absent
    # from the form are left untouched, so partial posts stay safe)
    _KEY_ALIASES = {"note": "header_note", "footer": "footer_note", "sign": "signature_line"}
    for aud in company_svc.AUDIENCES:
        prefix = f"lay_{aud}_"
        present = [k for k in keys if k.startswith(prefix)]
        if not present:
            continue
        lay = updates["report_layouts"].setdefault(aud, {})
        for bk in company_svc.BOOL_KEYS:
            lay[bk] = False
        for k in present:
            sub = _KEY_ALIASES.get(k[len(prefix):], k[len(prefix):])
            if sub in company_svc.BOOL_KEYS:
                lay[sub] = form.get(k) == "on"
            else:
                lay[sub] = str(form.get(k, "") or "")
    defaults = {}
    for key, _label in DEFAULT_REPORTS:
        name = "default_" + key
        if name in keys:
            aud = str(form.get(name, "") or "").strip()
            if aud in company_svc.AUDIENCES:
                defaults[key] = aud
    if defaults:
        updates["report_layouts"]["defaults"] = defaults
    company_svc.write_config(updates)
    return redirect("/settings?saved=1")


# ------------------------------------------------------------------- access
def _screen_paths() -> list[dict]:
    """All sidebar leaf paths (grouped for the matrix UI)."""
    screens: dict[str, dict] = {}

    def walk(group_def):
        for it in iter_items(group_def):
            p = (it.get("path") or "").rstrip("/") or "/"
            screens.setdefault(p, {"path": p, "label": it.get("label", p),
                                   "group": group_def["title"]})

    # grouped by the original sections so the matrix reads as before; the
    # flat sidebar carries the same admin screens (union kept as a safety net)
    for group_def in SIDEBAR_SECTIONS["admin"]:
        walk(group_def)
    for group_def in SIDEBAR["admin"]:
        walk(group_def)
    for it in NAV_ITEMS:
        p = (it.get("path") or "").rstrip("/") or "/"
        screens.setdefault(p, {"path": p, "label": it.get("label", p),
                               "group": "Top bar"})
    return sorted(screens.values(), key=lambda s: (s["group"], s["path"]))


@router.get("/access")
def access_page(request: Request, user=Depends(_require_admin),
                db: Session = Depends(get_main_session), saved: int = 0):
    screens = _screen_paths()
    rules = {(r.role, r.path): bool(r.allowed)
             for r in access_svc.all_rules(db)}
    matrix = []
    for s in screens:
        row = {"path": s["path"], "label": s["label"], "group": s["group"],
               "cells": {}}
        for role in ROLES:
            if (role, s["path"]) in rules:
                eff = rules[(role, s["path"])]
                row["cells"][role] = "on" if eff else "off"
            else:
                row["cells"][role] = "def" if access_svc.default_allowed(
                    role, s["path"]) else "def-off"
        matrix.append(row)
    return render(request, "access.html", {
        "user": user, "roles": ROLES, "matrix": matrix,
        "saved": bool(saved),
        "page_title": "Role Access Matrix",
    })


@router.post("/access")
async def access_save(request: Request, user=Depends(_require_admin),
                      db: Session = Depends(get_main_session)):
    form = await request.form()
    # every (role, path) checkbox arrives as access-<role>__<path> = on|off;
    # unchecked boxes are absent, so iterate the known screen list instead
    submitted = form.get("submitted_paths", "")
    paths = [p for p in submitted.split("\n") if p]
    for path in paths:
        for role in ROLES:
            state = form.get(f"access-{role}__{path}")
            if state == "on":
                access_svc.set_rule(db, role, path, True, user_id=user.id)
            elif state == "off":
                access_svc.set_rule(db, role, path, False, user_id=user.id)
            else:  # 'default' -> drop the override
                access_svc.clear_rule(db, role, path)
    db.commit()
    access_svc.refresh()
    return redirect("/access?saved=1")


# -------------------------------------------------------------- portability
@router.get("/portability")
def backup_page(request: Request, user=Depends(_require_admin),
                db: Session = Depends(get_main_session)):
    counts = porting.document_summary(porting.export_document(db))
    total = sum(r["count"] for r in counts)
    return render(request, "backup.html", {
        "user": user, "counts": counts, "total": total,
        "page_title": "Backup & Restore",
    })


@router.get("/portability/port.json")
def backup_export(user=Depends(_require_admin),
                  db: Session = Depends(get_main_session)):
    buf = porting.export_bytes(db)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    return StreamingResponse(
        iter([buf]),
        media_type="application/json",
        headers={"Content-Disposition":
                 f"attachment; filename=optiflow-port-{stamp}.json"})


@router.post("/portability/import")
async def backup_import(request: Request, user=Depends(_require_admin),
                        db: Session = Depends(get_main_session)):
    form = await request.form()
    up: UploadFile = form.get("file")
    mode = str(form.get("mode", "restore") or "restore")
    if mode not in ("restore", "merge"):
        mode = "restore"
    if mode == "restore" and str(form.get("confirm", "")).strip() != "RESTORE":
        raise HTTPException(400, "Type RESTORE in the confirmation field to replace database tables")
    if up is None or not up.filename:
        raise HTTPException(400, "choose a port file to import")
    payload = await up.read()
    try:
        doc = porting.read_document(payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        report = porting.restore(db, doc, mode=mode)
    except porting.ImportRefused as e:
        raise HTTPException(400, str(e))
    imported = sum(r["imported"] for r in report.values())
    return render(request, "backup_done.html", {
        "user": user, "report": report, "mode": mode,
        "imported": imported, "checks": porting.books_check(db),
        "filename": up.filename,
        "page_title": "Import complete",
    })


# ------------------------------------------------------------------- utils
def _raw_cfg() -> dict:
    from .. import config
    return config.load_config()


def _config_path():
    from .. import config
    return config._config_path()
