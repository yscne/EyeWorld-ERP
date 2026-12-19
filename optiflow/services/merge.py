"""Merge engine (runs on the HQ node).

Applies incoming shop changesets with domain-aware conflict rules:
  - stock_moves / sales / sale_lines / payments / grns / shifts ...
        append-only -> always insert, UUID idempotent, never update
  - stock levels derive from the ledger, so quantity conflicts are impossible
  - HQ-owned masters (products, brands, accounts, prices) -> HQ wins on clash
  - shop-owned masters (customers, prescriptions) -> last-writer-wins by
    updated_at (customers) or created_at (prescriptions append)
  - everything is audited into merge_log; rejected rows land in a review list
"""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import ChangeLog, MergeLog, SyncIdMap

# Tables that only HQ may modify; shop updates to them are rejected.
HQ_OWNED = {"products", "brands", "categories", "accounts", "shops", "users", "suppliers"}
# Append-only transactional tables (insert-only, no updates ever).
APPEND_ONLY = {
    "sales", "sale_lines", "payments", "grns", "grn_lines", "stock_moves",
    "po_lines", "purchase_orders", "journal_entries", "journal_lines",
    "prescriptions", "shifts", "transfers", "transfer_lines", "commissions",
    "receivables", "payables",
}
# Shop-owned master data -> LWW by updated_at/created_at column.
LWW = {"customers", "patients", "serials", "assets", "staff"}
# Natural business key per master entity, used to match rows that were
# seeded independently on each node (different uuids, same real-world row).
NATURAL_KEY = {
    "products": "sku",
    "accounts": "code",
    "shops": "code",
    "brands": "name",
    "categories": "name",
    "users": "username",
}

# Logical FKs: most numeric link columns are plain Integers (no DB-level
# ForeignKey), so _remap cannot discover them from metadata. This registry
# lists the parent references that must be rewritten to local ids on merge.
# shop_id is deliberately absent: documents are namespaced by shop_code.
LOGICAL_FK: dict[str, dict[str, str]] = {
    "sale_lines": {"sale_id": "sales", "product_id": "products"},
    "payments": {"sale_id": "sales"},
    "sales_order_lines": {"order_id": "sales_orders", "product_id": "products"},
    "sales_orders": {"customer_id": "customers", "patient_id": "patients",
                     "prescription_id": "prescriptions", "seller_id": "staff", "consultant_id": "staff"},
    "sales": {"customer_id": "customers", "order_id": "sales_orders",
              "seller_id": "staff", "consultant_id": "staff"},
    "customer_advances": {"order_id": "sales_orders", "customer_id": "customers"},
    "advance_allocations": {"sale_id": "sales", "customer_id": "customers"},
    "receivables": {"sale_id": "sales", "customer_id": "customers"},
    "quotations": {"customer_id": "customers", "order_id": "sales_orders"},
    "quotation_lines": {"quotation_id": "quotations", "product_id": "products"},
    "grns": {"po_id": "purchase_orders", "supplier_id": "suppliers"},
    "grn_lines": {"grn_id": "grns", "product_id": "products"},
    "purchase_orders": {"supplier_id": "suppliers"},
    "po_lines": {"po_id": "purchase_orders", "product_id": "products"},
    "stock_moves": {"product_id": "products"},
    "product_racks": {"product_id": "products"},
    "prescriptions": {"customer_id": "customers", "patient_id": "patients", "exam_id": "eye_exams"},
    "eye_exams": {"customer_id": "customers", "patient_id": "patients"},
    "visits": {"customer_id": "customers", "patient_id": "patients", "exam_id": "eye_exams",
               "prescription_id": "prescriptions", "order_id": "sales_orders"},
    "material_returns": {"product_id": "products", "request_id": "stock_requests",
                         "order_id": "sales_orders", "po_id": "purchase_orders",
                         "transfer_id": "transfers", "replacement_id": "stock_requests"},
    "patients": {"customer_id": "customers"},
    "stock_requests": {"order_id": "sales_orders", "transfer_id": "transfers",
                       "po_id": "purchase_orders"},
    "stock_request_lines": {"request_id": "stock_requests", "product_id": "products"},
    "journal_lines": {"entry_id": "journal_entries"},
    "transfers": {"product_id": "products"},
    "transfer_lines": {"transfer_id": "transfers", "product_id": "products"},
    "serials": {"sale_id": "sales"},
    "credit_notes": {"sale_id": "sales", "customer_id": "customers"},
    "payables": {"grn_id": "grns", "supplier_id": "suppliers"},
    "damages": {"product_id": "products"},
    "damage_lines": {"damage_id": "damages", "product_id": "products"},
}


def _parse_ts(val) -> datetime | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def apply_changeset(db: Session, shop_code: str, changes: list[dict], direction: str = "up") -> dict:
    """changes: [{entity, op, row_uuid, payload(JSON str), txn, seq}].
    direction "up" = shop -> HQ (HQ-owned updates rejected);
    direction "down" = HQ -> shop (HQ wins master-data clashes).
    Returns stats dict and writes merge_log rows.

    PK/FK remapping: shop-side integer PKs are local to the shop DB. On
    insert we strip the incoming id, insert with a fresh local id, and
    record the mapping; every FK column in the payload is rewritten via
    the map (or kept as-is when no mapping exists — ids match for
    seed-common rows and for same-origin data).
    """
    stats = {"applied": 0, "skipped": 0, "conflicts": 0, "rejected": 0}
    for ch in changes:
        entity, op = ch["entity"], ch["op"]
        row_uuid = ch.get("row_uuid", "")
        model_cls = MAPPER.get(entity)
        if model_cls is None:
            stats["skipped"] += 1
            _log(db, shop_code, ch, "rejected", "unknown entity")
            continue
        payload = json.loads(ch["payload"]) if isinstance(ch["payload"], str) else ch["payload"]
        existing = None
        if row_uuid:
            existing = db.execute(
                select(model_cls).where(model_cls.uuid == row_uuid)
            ).scalar_one_or_none()

        if existing is not None and payload.get("id") is not None:
            _remember_id(db, shop_code, entity, payload["id"], existing.id)

        if op == "insert":
            if direction == "up" and entity in HQ_OWNED:
                stats["rejected"] += 1
                _log(db, shop_code, ch, "rejected", f"{entity} is HQ-owned")
                continue
            if existing:
                stats["skipped"] += 1          # idempotent replay
                _log(db, shop_code, ch, "applied", "duplicate (idempotent skip)")
                continue
            remote_pk = payload.get("id")
            # child rows without a uuid column (lines, allocations) dedupe on
            # the shop->local id mapping left by their previous application
            if remote_pk is not None and not row_uuid:
                prior = db.execute(
                    select(SyncIdMap).where(SyncIdMap.shop_code == shop_code,
                                            SyncIdMap.entity == entity,
                                            SyncIdMap.remote_id == int(remote_pk))
                ).scalar_one_or_none()
                if prior:
                    stats["skipped"] += 1
                    _log(db, shop_code, ch, "applied", "duplicate (idempotent skip)")
                    continue
            payload = {k: v for k, v in payload.items() if k != "id"}
            # namespace human document numbers per shop (they are only
            # unique within the issuing node)
            if hasattr(model_cls, "number") and payload.get("number"):
                if not str(payload["number"]).startswith(f"{shop_code}-"):
                    payload["number"] = f"{shop_code}-{payload['number']}"
            # persist the source uuid so re-pushed changesets dedupe
            if hasattr(model_cls, "uuid") and not payload.get("uuid"):
                payload["uuid"] = row_uuid
            row = model_cls(**_coerce(model_cls, _remap(db, shop_code, model_cls, payload)))
            # natural-unique-key tables (e.g. leave_balances keyed by
            # staff+year) can collide when FKs remap onto existing rows;
            # reject just that row instead of failing the whole batch
            try:
                with db.begin_nested():
                    db.add(row)
                    db.flush()                  # assign local PK before mapping
            except IntegrityError:
                stats["rejected"] += 1
                _log(db, shop_code, ch, "rejected", "unique key conflict")
                continue
            if remote_pk is not None and getattr(row, "id", None) is not None:
                _remember_id(db, shop_code, entity, remote_pk, row.id)
            stats["applied"] += 1
            _log(db, shop_code, ch, "applied", "")
        elif op == "update":
            if entity in APPEND_ONLY or (direction == "up" and entity in HQ_OWNED):
                stats["rejected"] += 1
                _log(db, shop_code, ch, "rejected", f"{entity} is {'append-only' if entity in APPEND_ONLY else 'HQ-owned'}")
                continue
            if not existing:
                # Match on natural key first (master data can exist locally
                # with a different uuid when each node seeded independently).
                nat_col = NATURAL_KEY.get(entity)
                if nat_col and payload.get(nat_col):
                    existing = db.execute(
                        select(model_cls).where(getattr(model_cls, nat_col) == payload[nat_col])
                    ).scalar_one_or_none()
                    if existing:
                        if payload.get("id") is not None:
                            _remember_id(db, shop_code, entity, payload["id"], existing.id)
                        remapped = _remap(db, shop_code, model_cls, payload)
                        for k, v in _coerce(model_cls, remapped, skip_id=True).items():
                            setattr(existing, k, v)
                        stats["applied"] += 1
                        _log(db, shop_code, ch, "applied", "natural-key match")
                        continue
                # Update for a row we never saw -> insert it.
                payload_ins = _remap(db, shop_code, model_cls, {k: v for k, v in payload.items() if k != "id"})
                if hasattr(model_cls, "uuid") and not payload_ins.get("uuid"):
                    payload_ins["uuid"] = row_uuid
                row = model_cls(**_coerce(model_cls, payload_ins))
                try:
                    with db.begin_nested():
                        db.add(row)
                        db.flush()
                except IntegrityError:
                    stats["rejected"] += 1
                    _log(db, shop_code, ch, "rejected", "unique key conflict")
                    continue
                if payload.get("id") is not None and getattr(row, "id", None) is not None:
                    _remember_id(db, shop_code, entity, payload["id"], row.id)
                stats["applied"] += 1
                _log(db, shop_code, ch, "applied", "update-without-row -> insert")
                continue
            if entity in LWW:
                inc_ts = _parse_ts(payload.get("_captured_at")
                                   or payload.get("updated_at")
                                   or payload.get("created_at"))
                cur_ts = _parse_ts(getattr(existing, "updated_at", None) or getattr(existing, "created_at", None))
                wm = _watermark(db, shop_code, entity, row_uuid)
                if wm and (cur_ts is None or wm > cur_ts):
                    cur_ts = wm
                # Replay guard: change_log seqs are strictly ordered per
                # branch; a seq we already folded into this row would
                # otherwise re-apply on every retry (the row's own
                # created_at/updated_at never moves for LWW tables).
                if inc_ts and cur_ts and inc_ts <= cur_ts:
                    stats["skipped"] += 1
                    _log(db, shop_code, ch, "applied", "LWW: older update ignored")
                    continue
            remapped = _remap(db, shop_code, model_cls, payload)
            for k, v in _coerce(model_cls, remapped, skip_id=True).items():
                setattr(existing, k, v)
            if entity in LWW and payload.get("_captured_at"):
                stored = _parse_ts(payload["_captured_at"])
                if stored and (cur_ts is None or stored > cur_ts):
                    _remember_watermark(db, shop_code, entity, row_uuid, stored)
            stats["applied"] += 1
            _log(db, shop_code, ch, "applied", "")
        elif op == "delete":
            if entity in APPEND_ONLY or (direction == "up" and entity in HQ_OWNED):
                stats["rejected"] += 1
                reason = "append-only delete not allowed" if entity in APPEND_ONLY else f"{entity} is HQ-owned"
                _log(db, shop_code, ch, "rejected", reason)
                continue
            if existing:
                db.delete(existing)
            stats["applied"] += 1
            _log(db, shop_code, ch, "applied", "deleted")
    db.commit()
    return stats


def _remember_id(db: Session, shop_code: str, entity: str, remote_id, local_id) -> None:
    if remote_id is None or local_id is None:
        return
    found = db.execute(
        select(SyncIdMap).where(SyncIdMap.shop_code == shop_code,
                                SyncIdMap.entity == entity,
                                SyncIdMap.remote_id == int(remote_id))
    ).scalar_one_or_none()
    if found:
        found.local_id = int(local_id)
    else:
        db.add(SyncIdMap(shop_code=shop_code, entity=entity,
                         remote_id=int(remote_id), local_id=int(local_id)))
    # the session runs with autoflush=False; without this the map is invisible
    # to _remap's SELECT for later rows in the same changeset batch
    db.flush()


def _remap(db: Session, shop_code: str, model_cls, payload: dict) -> dict:
    """Rewrite parent references from remote (shop) ids to local ids.

    Uses real ForeignKey metadata plus the LOGICAL_FK registry for the
    many plain-Integer link columns the schema uses.
    """
    out = dict(payload)
    table = model_cls.__table__.name
    logical = LOGICAL_FK.get(table, {})
    for col in model_cls.__table__.columns:
        target = None
        if col.foreign_keys:
            target = next(iter(col.foreign_keys)).column.table.name
        elif col.name in logical:
            target = logical[col.name]
        if target is None or col.name not in out:
            continue
        val = out[col.name]
        if val is None:
            continue
        try:
            remote_id = int(val)
        except (TypeError, ValueError):
            continue
        m = db.execute(
            select(SyncIdMap).where(SyncIdMap.shop_code == shop_code,
                                    SyncIdMap.entity == target,
                                    SyncIdMap.remote_id == remote_id)
        ).scalar_one_or_none()
        if m:
            out[col.name] = m.local_id
    return out


def _coerce(model_cls, payload: dict, skip_id: bool = False) -> dict:
    """Map a JSON payload onto model columns with light type coercion."""
    cols = {c.name: c for c in model_cls.__table__.columns}
    out = {}
    for k, v in payload.items():
        if k not in cols or (skip_id and k == "id"):
            continue
        col = cols[k]
        if v is None:
            out[k] = None
            continue
        py_type = getattr(col.type, "python_type", str)
        try:
            if py_type is datetime:
                out[k] = _parse_ts(v)
            elif py_type is bool:
                out[k] = bool(v) if not isinstance(v, bool) else v
            elif py_type is int:
                out[k] = int(float(v))
            elif py_type is float:
                out[k] = float(v)
            else:
                out[k] = v
        except (ValueError, TypeError):
            out[k] = v
    # strip FK ints that point at rows merged with different local ids is NOT
    # an issue: all FKs are by local int id and merges keep original ids.
    return out


def _log(db: Session, shop_code: str, ch: dict, status: str, detail: str) -> None:
    db.add(MergeLog(
        shop_code=shop_code, txn=ch.get("txn", ""), entity=ch["entity"],
        row_uuid=ch.get("row_uuid", ""), op=ch["op"], status=status, detail=detail,
    ))


# filled by register_sync_models() at startup
MAPPER: dict[str, type] = {}


def _watermark_key(shop_code: str, entity: str, row_uuid: str) -> str:
    return f"lww:{shop_code}:{entity}:{row_uuid}"


def _watermark(db: Session, shop_code: str, entity: str, row_uuid: str) -> datetime | None:
    """Last _captured_at already folded into this row (LWW replay guard)."""
    if not row_uuid:
        return None
    from ..models import SyncState
    row = db.execute(select(SyncState).where(SyncState.key == _watermark_key(
        shop_code, entity, row_uuid))).scalar_one_or_none()
    return _parse_ts(row.value) if row else None


def _remember_watermark(db: Session, shop_code: str, entity: str,
                        row_uuid: str, ts: datetime) -> None:
    if not row_uuid:
        return
    from ..models import SyncState
    key = _watermark_key(shop_code, entity, row_uuid)
    row = db.execute(select(SyncState).where(SyncState.key == key)).scalar_one_or_none()
    val = ts.isoformat()
    if row:
        row.value = val
    else:
        db.add(SyncState(key=key, value=val))
