"""Company profile & report layout configuration.

Everything a shop manager would want to change without touching code lives in
ONE human-editable file: config.yaml (next to the app root, or the path in
OPTIFLOW_CONFIG). This module:

  - exposes merged defaults + file values for the `company` and
    `report_layouts` sections (read on every access; safe cache with
    explicit invalidation after saves);
  - writes the file back with a fully commented canonical layout, so the
    file stays self-documenting after any edit (from the Settings form or
    by hand).

Audiences for report print layouts: customer, manager, director, vendor,
auditor. Each layout controls the header block and footer of every printed
report; a report can pick its audience with ?for=… or fall back to the
configured default.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .. import config as app_config

AUDIENCES = ("customer", "manager", "director", "vendor", "auditor")

COMPANY_DEFAULTS: dict = {
    "adaptation_window_days": "30",
    "legal_name": "",
    "trade_name": "",
    "tagline": "",
    "address_line1": "",
    "address_line2": "",
    "city": "",
    "state": "Kerala",
    "pincode": "",
    "country": "India",
    "phone": "",
    "phone2": "",
    "whatsapp": "",
    "email": "",
    "website": "",
    "gstin": "",
    "pan": "",
    "cin": "",
    "drug_licence": "",
    "bank_name": "",
    "bank_account": "",
    "bank_ifsc": "",
    "bank_branch": "",
    "upi": "",
    "registered_hq": "",     # head-office description, printed under the name
    "invoice_terms": "",
    "invoice_note": "",
}

LAYOUT_DEFAULTS: dict = {
    "customer": {
        "header_note": "Thank you for your business!",
        "show_address": True, "show_gstin": True, "show_contacts": True,
        "show_bank": True, "show_logo": True, "show_tagline": True,
        "show_printed_by": False, "show_page_numbers": True,
        "signature_line": "Customer signature", "footer_note": "",
    },
    "manager": {
        "header_note": "Internal — for branch management",
        "show_address": False, "show_gstin": False, "show_contacts": False,
        "show_bank": False, "show_logo": True, "show_tagline": True,
        "show_printed_by": True, "show_page_numbers": True,
        "signature_line": "Prepared by", "footer_note": "",
    },
    "director": {
        "header_note": "Board copy — management accounts",
        "show_address": False, "show_gstin": False, "show_contacts": False,
        "show_bank": False, "show_logo": True, "show_tagline": False,
        "show_printed_by": True, "show_page_numbers": True,
        "signature_line": "Director", "footer_note": "",
    },
    "vendor": {
        "header_note": "Please quote our GSTIN on all correspondence",
        "show_address": True, "show_gstin": True, "show_contacts": True,
        "show_bank": True, "show_logo": True, "show_tagline": False,
        "show_printed_by": False, "show_page_numbers": True,
        "signature_line": "Authorised signatory", "footer_note": "",
    },
    "auditor": {
        "header_note": "Statutory audit working paper",
        "show_address": True, "show_gstin": True, "show_contacts": True,
        "show_bank": True, "show_logo": True, "show_tagline": False,
        "show_printed_by": True, "show_page_numbers": True,
        "signature_line": "Auditor", "footer_note": "",
    },
}

# Default print audience per report family (key = print_title used by the
# template, lower-cased prefix match). Configurable in report_layouts.defaults.
REPORT_AUDIENCE_DEFAULTS: dict = {
    "quotation": "customer", "sales order": "customer",
    "tax invoice": "customer", "receipt": "customer",
    "credit note": "customer", "purchase invoice": "vendor",
    "purchase order": "vendor",
    "profit": "manager", "balance sheet": "director",
    "trial balance": "auditor", "day book": "auditor", "cash book": "manager",
    "general ledger": "auditor", "ageing": "manager", "gst": "auditor",
    "cost control": "director", "budget": "director",
}

BOOL_KEYS = {"show_address", "show_gstin", "show_contacts", "show_bank",
             "show_logo", "show_tagline", "show_printed_by", "show_page_numbers"}

_CACHE: dict = {}


def _cfg() -> dict:
    return app_config.load_config()


def company() -> dict:
    """Merged company profile (file values win over defaults; sensible
    fallbacks: trade_name -> app.name; tagline -> app tagline)."""
    raw = _cfg().get("company") or {}
    out = dict(COMPANY_DEFAULTS)
    out.update({k: v for k, v in raw.items() if v is not None})
    app_id = app_config.app_identity()
    if not out.get("trade_name"):
        out["trade_name"] = out.get("legal_name") or app_id.get("name", "OptiFlow")
    if not out.get("legal_name"):
        out["legal_name"] = out.get("trade_name") or app_id.get("name", "OptiFlow")
    if not out.get("tagline"):
        out["tagline"] = app_id.get("tagline", "")
    return out


def report_layout(audience: str | None = None, report_title: str = "") -> dict:
    """Print layout for an audience. Falls back: explicit audience ->
    per-report default (REPORT_AUDIENCE_DEFAULTS / report_layouts.defaults)
    -> 'manager'. Layout values merge file-over-defaults."""
    aud = (audience or "").strip().lower()
    if aud not in AUDIENCES:
        aud = default_audience(report_title)
    layouts = _cfg().get("report_layouts") or {}
    merged = dict(LAYOUT_DEFAULTS.get(aud) or LAYOUT_DEFAULTS["manager"])
    merged.update({k: v for k, v in (layouts.get(aud) or {}).items() if v is not None})
    merged["audience"] = aud
    return merged


def default_audience(report_title: str) -> str:
    layouts = _cfg().get("report_layouts") or {}
    overrides = layouts.get("defaults") or {}
    t = (report_title or "").strip().lower()
    for prefix, aud in overrides.items():
        if str(prefix).lower() in t and aud in AUDIENCES:
            return aud
    for prefix, aud in REPORT_AUDIENCE_DEFAULTS.items():
        if t.startswith(prefix):
            return aud
    return "manager"


# ---------------------------------------------------------------- write-back
_HEADER = """# =============================================================================
# OptiFlow configuration  —  EDIT THIS FILE FREELY, then restart the app
# (or open System -> Settings in the app, which rewrites this file for you).
# =============================================================================
"""

_SECTIONS: list[tuple[str, str]] = [
    ("mode", 'Running shape of this node: "hq" (central server) or "shop" (branch).'),
    ("app", "On-screen identity: name, logo (path or URL), tagline."),
    ("company", "COMPANY PROFILE — printed on every report/invoice. Fill in once; "
                "used by all shops on this node. Branch-specific address/phone/GSTIN "
                "live in the Shops screen (Network -> Shops)."),
    ("report_layouts", "PRINT LAYOUTS per audience: customer, manager, director, "
                       "vendor, auditor. Toggle header/footer elements and set the "
                       "note + signature line each audience sees. `defaults` maps a "
                       "report-title prefix to its default audience (override per "
                       "print with ?for=audience)."),
    ("ui", "Decorative login background: bg_image, bg_image_opacity (0-1), bg_tint."),
    ("security", "secret_key: set a fixed value in production so logins survive restarts."),
    ("seed_user", "First-run administrator (only used when the database is empty)."),
    ("sync", "Shop-node sync: central_url, shop_id, token, interval_sec."),
]


def _dump_section(lines: list[str], comment: str, key: str, value) -> None:
    lines.append(f"# --- {comment}")
    lines.append(f"{key}:")
    for lk, lv in (value or {}).items():
        if isinstance(lv, bool):
            lines.append(f"  {lk}: {'true' if lv else 'false'}")
        elif isinstance(lv, (int, float)):
            lines.append(f"  {lk}: {lv}")
        elif isinstance(lv, dict):
            lines.append(f"  {lk}:")
            for k2, v2 in lv.items():
                v2s = _scalar_yaml(v2)
                lines.append(f"    {k2}: {v2s}")
        else:
            lines.append(f"  {lk}: {_scalar_yaml(lv)}")
    lines.append("")


def _scalar_yaml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None or v == "":
        return '""'
    s = str(v)
    if any(ch in s for ch in ":#{}[]&*!|>'\"%@`,") or s != s.strip() or s.lower() in ("true", "false", "null", "yes", "no"):
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return s


def write_config(updates: dict) -> Path:
    """Merge `updates` into config.yaml and rewrite it with the canonical
    commented layout. Unknown top-level keys survive (round-tripped)."""
    path = app_config._config_path()
    raw: dict = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text()) or {}
    for section, values in (updates or {}).items():
        if isinstance(values, dict) and isinstance(raw.get(section), dict):
            raw[section].update(values)
        else:
            raw[section] = values
    lines = [_HEADER.rstrip("\n"), ""]
    written = set()
    for key, comment in _SECTIONS:
        if key in raw:
            val = raw[key]
            if isinstance(val, dict):
                _dump_section(lines, comment, key, val)
            else:
                lines.append(f"# --- {comment}")
                lines.append(f"{key}: {_scalar_yaml(val)}")
                lines.append("")
            written.add(key)
    # anything else the file carried that we don't know about
    for key, val in raw.items():
        if key in written:
            continue
        if isinstance(val, dict):
            _dump_section(lines, "custom section", key, val)
        else:
            lines.append(f"{key}: {_scalar_yaml(val)}")
            lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n")
    app_config.load_config(force=True)
    _CACHE.clear()
    return path
