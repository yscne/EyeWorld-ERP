"""A special order has line-specific instructions and, if needed, its own stock identity.

On the bill only what billing needs is asked: the category, the particulars
(name), the brand, the eye and power of a lens, the rate. The rest (index,
coating, fitting sizes...) is filled on the order page right after saving
(complete); until then the line is marked incomplete and head office cannot
send it to a supplier."""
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


def summary(raw, brand: bool = True):
    """The details in one line. The name is left out: it is the line's own description.
    The order page shows the brand on its own, so it passes brand=False."""
    if not raw:
        return ""
    details = json.loads(raw)
    fields = {**({"brand": "Brand"} if brand else {}), **FIELDS[details["kind"]]}
    text = " · ".join(f"{label.split(' (')[0]} {details[k]}{' mm' if k in MEASUREMENTS or k in ('curve', 'diameter') else ''}"
                      for k, label in {**fields, "notes": "Notes"}.items() if k != "name" and details.get(k))
    if details.get("incomplete"):
        text = (text + " · " if text else "") + "details to come"
    return text


def details_of(raw) -> dict:
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def incomplete(raw) -> bool:
    """A line billed without its full special order details yet."""
    return bool(details_of(raw).get("incomplete"))


def missing(details: dict) -> list[str]:
    """The details still to fill (labels), the name aside: it is on the bill."""
    fields = FIELDS.get(details.get("kind"), {})
    return [label for key, label in fields.items()
            if key != "name" and not str(details.get(key) or "").strip()]


def _check(key, label, val):
    if len(val) > (500 if key == "notes" else 160):
        raise ValueError(f"{label} is too long")
    if val and key in NUMERIC and number(val, label) <= 0:
        raise ValueError(f"{label} must be positive")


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
    default = product.tax_rate if product else look.tax(cat)
    tax = default if ln.get("tax_rate") in (None, "") else number(ln["tax_rate"], "GST rate")
    if tax is None:
        raise ValueError(f"Configure GST for {cat.name} before adding a special order")
    details = dict(category=cat.id, kind=cat.kind)
    # the bill asks only for the particulars; the rest may come after billing
    for key, label in {**FIELDS[cat.kind], "notes": "Notes"}.items():
        val = str(data.get(key) if data.get(key) is not None else "").strip()
        if key == "name" and not val:
            raise ValueError("Enter the particulars of the special order (what it is)")
        _check(key, label, val)
        details[key] = val
    brand = str(ln.get("brand") or data.get("brand") or "").strip()[:60]
    if brand:
        details["brand"] = brand
    if missing(details):
        details["incomplete"] = True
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
    if cat.kind == "lens" and details.get("ipd"):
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
                          price=price, tax_rate=tax,
                          tax_rate_id=cat.tax_rate_id if tax == default else None)
        session.add(product)
        session.flush()
    details["custom"] = not product.active and product.sku == "SO-" + product.uuid
    if details["custom"]:
        details["original"] = product.id
    return dict(ln, product_id=product.id, description=details["name"], unit_price=price,
                incl_tax=True, tax_rate=tax, force_order=cat.kind != "service", brand=brand,
                special_details=json.dumps(details, ensure_ascii=False)), product


def complete(details: dict, data: dict) -> dict:
    """The special order details filled after billing: every field the kind
    has (notes aside) is needed now. Returns the new details."""
    fields = FIELDS.get(details.get("kind"))
    if not fields:
        raise ValueError("This line has no special order details")
    out = dict(details)
    for key, label in {**fields, "notes": "Notes"}.items():
        if key == "name":
            continue
        val = str(data.get(key) if data.get(key) is not None else details.get(key) or "").strip()
        if not val and key != "notes":
            raise ValueError(f"Enter {label}")
        _check(key, label, val)
        out[key] = val
    if "brand" in data:
        brand = str(data.get("brand") or "").strip()[:60]
        if brand:
            out["brand"] = brand
        else:
            out.pop("brand", None)
    out.pop("incomplete", None)
    return out
