"""Version-safe data porting: export/import the whole node as JSON.

Design goals (why not a raw table copy):
  - the payload is a GENERAL FORMAT: one JSON document, rows keyed by stable
    `uuid` (not autoincrement ids), every row a plain dict of column -> value;
  - SCHEMA TOLERANT: the importer maps rows onto the CURRENT schema by column
    name. Columns that disappeared are ignored; new columns get defaults;
    tables this version dropped are reported but never fatal;
  - FK SAFE: a restore into an empty node preserves source ids (exact
    snapshot); a merge import remaps every FK through
    source-id -> source-uuid -> destination-id;
  - HUMAN INSPECTABLE: the file is plain JSON a manager can open, review or
    hand-edit before importing.

Document shape:
{
  "format": "optiflow-port",
  "format_version": 1,
  "app_version": "...",
  "exported_at": "ISO-8601",
  "mode": "hq|shop",
  "tables": { "products": {"count": 123, "rows": [ ... ] }, ... }
}

Sync machinery (change_log / sync_state / merge_log / sync_id_map) is rebuilt
by the sync engine, never copied.
"""
from __future__ import annotations

import json
from datetime import date, datetime

from sqlalchemy import inspect as sa_inspect, select, text
from sqlalchemy.orm import Session

from ..models import Base

FORMAT = "optiflow-port"
FORMAT_VERSION = 1

SKIP_TABLES = {"change_log", "sync_state", "merge_log", "sync_id_map", "user_sessions"}

# Master rows every install creates or types in for itself, so the same thing has
# a different uuid on each machine. A merge links to the row already here.
NATURAL_KEYS = {"categories": "name", "brands": "name", "products": "sku"}


def app_version() -> str:
    try:
        from .. import config
        return str((config.load_config().get("app") or {}).get("version", "1.0"))
    except Exception:
        return "1.0"


# ---------------------------------------------------------------- export
def _jsonable(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def export_document(db: Session) -> dict:
    tables: dict = {}
    for mapper in sorted(Base.registry.mappers, key=lambda m: m.class_.__tablename__):
        cls = mapper.class_
        name = cls.__tablename__
        if name in SKIP_TABLES:
            continue
        cols = [c.name for c in cls.__table__.columns]
        rows = []
        for obj in db.execute(select(cls)).scalars():
            rows.append({c: _jsonable(getattr(obj, c)) for c in cols})
        tables[name] = {"count": len(rows), "rows": rows}
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app_version": app_version(),
        "exported_at": datetime.utcnow().isoformat(),
        "mode": _mode(),
        "tables": tables,
    }


def _mode() -> str:
    try:
        from .. import config
        return config.mode()
    except Exception:
        return "hq"


def export_bytes(db: Session) -> bytes:
    doc = export_document(db)
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------- import
def read_document(payload: bytes) -> dict:
    doc = json.loads(payload.decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("not an OptiFlow port file (missing format tag)")
    if int(doc.get("format_version", 0)) > FORMAT_VERSION:
        raise ValueError(
            f"port file is newer (format {doc.get('format_version')}) than this "
            f"software ({FORMAT_VERSION}) — please update OptiFlow first")
    return doc


def document_summary(doc: dict) -> list[dict]:
    out = []
    for name, t in (doc.get("tables") or {}).items():
        out.append({"table": name, "count": int(t.get("count", len(t.get("rows", []))))})
    out.sort(key=lambda r: -r["count"])
    return out


def _inspector(db: Session):
    return sa_inspect(db.bind)


def _present_tables(db: Session) -> set[str]:
    return set(_inspector(db).get_table_names())


def _target_columns(db: Session, table: str) -> list[str]:
    return [c["name"] for c in _inspector(db).get_columns(table)]


def _fk_targets(db: Session, table: str) -> list[tuple[str, str]]:
    """[(column, referred_table)] for a table's FKs (self-refs excluded)."""
    out = []
    for fk in _inspector(db).get_foreign_keys(table):
        ref = fk.get("referred_table")
        for col in fk.get("constrained_columns") or []:
            if ref and ref != table:
                out.append((col, ref))
    return out


_SINGULAR_MAP: dict[str, str] | None = None


def _singular_map() -> dict[str, str]:
    """stem -> table name (product -> products, category -> categories, ...).
    Many OptiFlow models carry plain Integer *_id columns without declared FK
    constraints; this lets the merge importer remap them anyway."""
    global _SINGULAR_MAP
    if _SINGULAR_MAP is not None:
        return _SINGULAR_MAP
    m: dict[str, str] = {}
    for t in Base.metadata.tables:
        cands = []
        if t.endswith("ies"):
            cands.append(t[:-3] + "y")
        if t.endswith(("ses", "xes", "zes", "ches", "shes")):
            cands.append(t[:-2])
        if t.endswith("s") and not t.endswith("ss"):
            cands.append(t[:-1])
        for c in cands:
            m.setdefault(c, t)
    _SINGULAR_MAP = m
    return m


def _link_columns(db: Session, table: str) -> dict[str, set[str]]:
    """{column: tables it may point to}: declared FKs plus *_id columns matched
    by name (sale_lines.product_id has no declared FK in this schema)."""
    out: dict[str, set[str]] = {}
    for col, ref in _fk_targets(db, table):
        out.setdefault(col, set()).add(ref)
    for col in _target_columns(db, table):
        ref = _singular_map().get(col[:-3]) if col.endswith("_id") else None
        if ref and ref != table:
            out.setdefault(col, set()).add(ref)
    return out


def _import_order(db: Session, tables_in: dict) -> list[str]:
    deps: dict[str, set[str]] = {}
    present = _present_tables(db)
    for t in tables_in:
        fks = set()
        if t in present:
            fks = {ref for refs in _link_columns(db, t).values() for ref in refs} & set(tables_in)
        deps[t] = fks
    order: list[str] = []
    seen: set[str] = set()

    def visit(t: str, stack: set) -> None:
        if t in seen or t in stack:
            return
        stack.add(t)
        for d in sorted(deps.get(t, ())):
            visit(d, stack)
        stack.discard(t)
        seen.add(t)
        order.append(t)

    for t in sorted(tables_in):
        visit(t, set())
    return order


def _set_sequence(db: Session, table: str) -> None:
    has_seq = db.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    )).scalar()
    if not has_seq:
        return
    db.execute(text(
        f"INSERT INTO sqlite_sequence(name, seq) SELECT '{table}', "
        f"COALESCE((SELECT MAX(id) FROM {table}), 0) "
        f"WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = '{table}')"))
    db.execute(text(
        f"UPDATE sqlite_sequence SET seq = (SELECT MAX(id) FROM {table}) "
        f"WHERE name = '{table}' AND seq < (SELECT MAX(id) FROM {table})"))


def restore(db: Session, doc: dict, mode: str = "restore") -> dict:
    """Import a port document.

    mode='restore' (default): target tables in the file are WIPED first and
      rows re-inserted with their original ids — exact snapshot semantics,
      also the path for migrating into a fresh, newer-version database.
    mode='merge': nothing is wiped; rows are upserted by uuid and every FK
      int is remapped source-id -> source-uuid -> destination-id.

    Returns a per-table report for the UI banner.
    """
    tables_in = doc.get("tables") or {}
    present = _present_tables(db)
    report: dict = {}

    # defer FK checks to commit: wipes/inserts can interleave freely, and a
    # genuinely broken import fails loudly at commit instead of midway.
    # The pragma is a no-op inside an open transaction, so close any first.
    db.commit()
    db.execute(text("PRAGMA defer_foreign_keys = ON"))

    order = _import_order(db, tables_in)

    # ---- uuid indexes
    src_id_to_uuid: dict[str, dict[int, str]] = {}   # table -> {src_id: uuid}
    dst_uuid_to_id: dict[str, dict[str, int]] = {}   # table -> {uuid: dst_id}
    for t, data in tables_in.items():
        if t not in present:
            continue
        if "uuid" in set(_target_columns(db, t)):
            rows = db.execute(text(f"SELECT id, uuid FROM {t}")).all()
            dst_uuid_to_id[t] = {u: i for i, u in rows if u}
        for r in (data.get("rows") or []):
            if r.get("uuid"):
                try:
                    src_id_to_uuid.setdefault(t, {})[int(r["id"])] = r["uuid"]
                except (TypeError, ValueError):
                    pass

    def remap_val(refs: set[str], val):
        """source FK int -> destination id via the uuid bridge."""
        for ref in refs:
            u = src_id_to_uuid.get(ref, {}).get(val)
            if u is not None and u in dst_uuid_to_id.get(ref, {}):
                return dst_uuid_to_id[ref][u]
        return val

    if mode == "restore":
        # 1) detach self-references (categories.parent_id etc.) so a single
        #    DELETE per table can't trip against rows of the same table
        for t in order:
            for fk_col, ref in _fk_targets(db, t):
                if ref == t:
                    db.execute(text(f"UPDATE {t} SET {fk_col} = NULL"))
        # 2) wipe leaf-first: children before the parents that reference them
        for t in reversed(order):
            db.execute(text(f"DELETE FROM {t}"))

    for t in order:
        if t not in present or t not in tables_in:
            continue
        rows = tables_in[t].get("rows") or []
        tgt_cols = _target_columns(db, t)
        tgt_set = set(tgt_cols)
        n = 0
        if mode == "restore":
            common = [c for c in tgt_cols
                      if c == "id" or any(c in r for r in rows[:20])]
            # NOT NULL columns absent from the source (older/newer schema)
            # must still land: fill them with a safe default
            nullables = {c["name"] for c in _inspector(db).get_columns(t)
                         if c.get("nullable", True)}
            common += [c for c in tgt_cols
                       if c not in common and c not in nullables and c != "id"]
            for row in rows:
                params = {}
                for c in common:
                    v = row.get(c)
                    if v is None and c not in nullables and c != "id":
                        v = ""
                    params[c] = v
                cols_sql = ", ".join(common)
                ph = ", ".join(":" + c for c in common)
                db.execute(text(f"INSERT INTO {t} ({cols_sql}) VALUES ({ph})"), params)
                n += 1
            _set_sequence(db, t)
        else:
            has_uuid = "uuid" in tgt_set
            links = _link_columns(db, t)
            key = NATURAL_KEYS.get(t)
            here = dict(db.execute(text(f"SELECT {key}, id FROM {t}")).all()) if key else {}
            for row in rows:
                common = [c for c in tgt_cols if c in row]
                vals = {c: row.get(c) for c in common}
                for col in list(vals):
                    if col in links:
                        vals[col] = remap_val(links[col], vals[col])
                existing = None
                if has_uuid and vals.get("uuid"):
                    existing = db.execute(
                        text(f"SELECT id FROM {t} WHERE uuid = :u"),
                        {"u": vals["uuid"]}).scalar()
                if existing is not None:
                    sets = ", ".join(f"{c} = :{c}" for c in common if c != "id")
                    if sets:
                        params = dict(vals)
                        params["id"] = existing
                        db.execute(text(f"UPDATE {t} SET {sets} WHERE id = :id"), params)
                elif key and has_uuid and vals.get("uuid") and row.get(key) in here:
                    dst_uuid_to_id.setdefault(t, {})[vals["uuid"]] = here[row[key]]
                    continue
                else:
                    ins = [c for c in common if c != "id"]
                    if not ins:
                        continue
                    cols_sql = ", ".join(ins)
                    ph = ", ".join(":" + c for c in ins)
                    new_id = db.execute(text(f"INSERT INTO {t} ({cols_sql}) VALUES ({ph})"),
                                        {c: vals.get(c) for c in ins}).lastrowid
                    # rows imported after this one link to the id it has here
                    if has_uuid and vals.get("uuid"):
                        dst_uuid_to_id.setdefault(t, {})[vals["uuid"]] = new_id
                n += 1
            _set_sequence(db, t)
        report[t] = {"imported": n, "source": len(rows), "missing_table": False}

    for t, data in tables_in.items():
        if t not in report:
            report[t] = {"imported": 0, "source": int(data.get("count", 0)),
                         "missing_table": t not in present}
    db.commit()
    return report
