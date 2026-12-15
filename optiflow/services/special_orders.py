"""A special order has line-specific instructions and, if needed, its own stock identity."""
import json
import math

from ..models import Product, uid

MEASUREMENTS = {"a": "A size", "b": "B size", "dbl": "DBL", "ipd": "IPD",
                "rpd": "RPD", "lpd": "LPD", "rfh": "RFH", "lfh": "LFH"}
FIELDS = {
    "lens": {"name": "Lens data (brand, design and material)", "index": "Index",
             "coating": "Coating", "frame": "Frame type (metal, plastic, etc.)", **MEASUREMENTS},
    "contact_lens": {"name": "Contact lens (brand and design)", "curve": "Base curve (mm)",
                     "diameter": "Diameter (mm)", "pack": "Pack size and replacement schedule"},
    "frame": {"name": "Frame or eyewear (brand and model)", "colour": "Colour", "size": "Size"},
    "solution": {"name": "Solution (brand and type)", "pack": "Bottle or pack size"},
    "accessory": {"name": "Accessory and variant"},
    "service": {"name": "Service description"},
}
NUMERIC = [*MEASUREMENTS, "index", "curve", "diameter"]


def summary(raw):
    if not raw:
        return ""
    details = json.loads(raw)
    fields = FIELDS[details["kind"]]
    return " · ".join(f"{label.split(' (')[0]} {details[k]}{' mm' if k in MEASUREMENTS or k in ('curve', 'diameter') else ''}"
                      for k, label in {**fields, "notes": "Notes"}.items() if details.get(k))


def number(value, label):
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        n = math.nan
    if not math.isfinite(n):
        raise ValueError(f"Enter a valid {label}")
    return n


def prepare(session, look, ln, product, remake, previous=None):
    data = ln["special"]
    if not isinstance(data, dict):
        raise ValueError("Enter the special order details")
    if not product and not isinstance(data.get("category"), int):
        raise ValueError("Choose a category for the special order")
    cat = look.category(product) if product else look.by_id.get(data["category"])
    if not cat or not cat.active or cat.kind not in FIELDS:
        raise ValueError("Choose a category for the special order")
    tax = product.tax_rate if product else look.tax(cat)
    if tax is None:
        raise ValueError(f"Configure GST for {cat.name} before adding a special order")
    details = dict(category=cat.id, kind=cat.kind)
    for key, label in {**FIELDS[cat.kind], "notes": "Notes"}.items():
        val = str(data.get(key) if data.get(key) is not None else "").strip()
        if not val and key != "notes":
            raise ValueError(f"Enter {label}")
        if len(val) > (500 if key == "notes" else 160):
            raise ValueError(f"{label} is too long")
        if key in NUMERIC and number(val, label) <= 0:
            raise ValueError(f"{label} must be positive")
        details[key] = val
    if cat.has_power and cat.kind in ("lens", "contact_lens"):
        if ln.get("rx_eye") not in ("od", "os", "ou"):
            raise ValueError("Choose right, left or both eyes for the lens")
        number(ln.get("rx_sph"), "sphere (use 0 for plano)")
        for k in ("rx_cyl", "rx_axis", "rx_add"):
            if ln.get(k) not in (None, ""):
                number(ln[k], k)
        if float(ln.get("rx_cyl") or 0) and ln.get("rx_axis") in (None, ""):
            raise ValueError("Enter the axis for a cylinder power")
        if not 0 <= float(ln.get("rx_axis") or 0) <= 180:
            raise ValueError("Axis must be between 0 and 180")
    price = round(number(ln.get("unit_price"), "rate"), 2)
    if price <= 0 and not remake:
        raise ValueError("Enter a positive rate including GST")
    if cat.kind == "lens":
        ln = dict(ln, rx_pd=details["ipd"])
    if not product and previous and isinstance(data.get("original"), int):
        old = previous.pop(data["original"], None)
        if (old and not old.active and old.sku == "SO-" + old.uuid and old.category_id == cat.id
                and old.name == details["name"] and old.price == price and old.tax_rate == tax):
            product = old
    if not product:
        # Never pool unrelated prescriptions or expose them in the active catalogue.
        key = uid()
        product = Product(uuid=key, sku="SO-" + key, active=False, min_level=0,
                          name=details["name"], category_id=cat.id, kind=cat.kind,
                          price=price, tax_rate=tax, tax_rate_id=cat.tax_rate_id)
        session.add(product)
        session.flush()
    details["custom"] = not product.active and product.sku == "SO-" + product.uuid
    if details["custom"]:
        details["original"] = product.id
    return dict(ln, product_id=product.id, description=details["name"], unit_price=price,
                incl_tax=True, tax_rate=tax, force_order=cat.kind != "service",
                special_details=json.dumps(details, ensure_ascii=False)), product
