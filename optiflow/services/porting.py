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
NATURAL_KEYS = {"categories": "name", "brands": "name", "products": "sku", "accounts": "code"}

# *_id columns whose name does not say which table they point to.
LINK_OVERRIDES = {
    "entry_id": "journal_entries", "invoice_id": "purchase_invoices", "exam_id": "eye_exams",
    "fy_id": "financial_years", "po_id": "purchase_orders", "staff_id": "staff",
    "run_id": "payroll_runs", "cashier_id": "users", "sales_order_id": "sales_orders",
}


class ImportRefused(ValueError):
    """The file would have left wrong or broken records; nothing was written."""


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
    tables = set(Base.metadata.tables)
    for col in _target_columns(db, table):
        if not col.endswith("_id"):
            continue
        stem = col[:-3]
        ref = LINK_OVERRIDES.get(col) or _singular_map().get(stem) or (stem if stem in tables else None)
        if ref and ref != table:
            out.setdefault(col, set()).add(ref)
    return out


def _health(db: Session, tables) -> set[tuple]:
    """Everything wrong with these tables that an import could cause:
    links to rows that are not there, journal entries whose debits and credits
    differ, and stock below zero."""
    present = _present_tables(db)
    out: set[tuple] = set()
    for t in sorted(set(tables) & present):
        for col, refs in _link_columns(db, t).items():
            refs = sorted(r for r in refs if r in present and "id" in _target_columns(db, r))
            if not refs:
                continue
            found = " OR ".join(f"EXISTS (SELECT 1 FROM {r} WHERE {r}.id = {t}.{col})" for r in refs)
            for rid, val in db.execute(text(
                    f"SELECT rowid, {col} FROM {t} WHERE {col} IS NOT NULL AND {col} != 0 AND NOT ({found})")):
                out.add(("link", t, col, rid, val))
    if "journal_lines" in present:
        for (eid,) in db.execute(text(
                "SELECT entry_id FROM journal_lines GROUP BY entry_id "
                "HAVING ABS(SUM(debit) - SUM(credit)) > 0.005")):
            out.add(("unbalanced", "journal_entries", "", eid, None))
    if "stock_moves" in present:
        for pid, sid in db.execute(text(
                "SELECT product_id, shop_id FROM stock_moves GROUP BY product_id, shop_id "
                "HAVING SUM(qty) < -0.000001")):
            out.add(("negative", "stock_moves", "", pid, sid))
    return out


def _describe(problem: tuple) -> str:
    kind, t, col, rid, val = problem
    if kind == "link":
        return f"{t} row {rid}: {col} = {val} points to a record that does not exist"
    if kind == "unbalanced":
        return f"journal entry {rid}: debits and credits do not match"
    if kind == "negative":
        return f"product {rid} would have stock below zero in shop {val}"
    return f"{t} row {rid}: {val}"


def books_check(db: Session) -> list[dict]:
    """Do the books agree with the records behind them? For the page after an import."""
    present = _present_tables(db)
    if not {"accounts", "journal_lines"} <= present:
        return []

    def gl(where: str) -> float:
        return float(db.execute(text(
            "SELECT COALESCE(SUM(l.debit - l.credit), 0) FROM journal_lines l "
            f"JOIN accounts a ON a.id = l.account_id WHERE {where}")).scalar() or 0)

    def row(name, ledger, books, what):
        diff = round(ledger - books, 2)
        return {"name": name, "ok": abs(diff) < 0.01, "ledger": round(ledger, 2), "books": round(books, 2),
                "diff": diff, "what": what}

    d, c = db.execute(text("SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0) FROM journal_lines")).one()
    out = [row("Trial balance", float(d), float(c), "total debits / total credits")]
    if "stock_moves" in present:
        stock = float(db.execute(text("SELECT COALESCE(SUM(qty * unit_cost), 0) FROM stock_moves")).scalar() or 0)
        out.append(row("Stock value", stock, gl("(a.code >= '1300' AND a.code < '1340') OR a.code = '1390'"),
                       "stock on hand at cost / inventory accounts"))
    if "payables" in present:
        owed = float(db.execute(text("SELECT COALESCE(SUM(amount - paid), 0) FROM payables")).scalar() or 0)
        out.append(row("Owed to suppliers", owed, -gl("a.code IN ('2100', '2105')"),
                       "open supplier bills / accounts payable"))
    if "receivables" in present:
        due = float(db.execute(text("SELECT COALESCE(SUM(amount - paid), 0) FROM receivables")).scalar() or 0)
        out.append(row("Owed by customers", due, gl("a.code IN ('1200', '1205', '1210')"),
                       "open customer balances / accounts receivable"))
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

    Either everything lands or nothing does: if the file would leave a link
    to a missing record, a journal entry that does not balance or stock below
    zero, it is rolled back and ImportRefused says why.

    Returns a per-table report for the UI banner.
    """
    tables_in = doc.get("tables") or {}
    present = _present_tables(db)

    # defer FK checks to commit: wipes/inserts can interleave freely, and a
    # genuinely broken import fails loudly at commit instead of midway.
    # The pragma is a no-op inside an open transaction, so close any first.
    db.commit()
    before = _health(db, tables_in)
    db.commit()
    db.execute(text("PRAGMA defer_foreign_keys = ON"))
    try:
        report = _write(db, tables_in, present, mode)
        db.flush()
        problems = report.pop("_problems")
        new = sorted(_health(db, tables_in) - before, key=str)
        if problems or new:
            lines = problems + [_describe(p) for p in new]
            raise ImportRefused(
                f"Nothing was imported: the file would leave {len(lines)} wrong record(s). "
                + "; ".join(lines[:8]) + (" …" if len(lines) > 8 else ""))
        db.commit()
    except ImportRefused:
        db.rollback()
        raise
    except Exception as e:  # constraint errors and the like: refuse, never half-import
        db.rollback()
        raise ImportRefused(f"Nothing was imported: {type(e).__name__}: {str(e).splitlines()[0][:300]}") from e
    return report


def _write(db: Session, tables_in: dict, present: set[str], mode: str) -> dict:
    report: dict = {}
    problems: list[str] = []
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

    def remap_val(refs: set[str], val, where: str):
        """source FK int -> destination id via the uuid bridge."""
        for ref in refs:
            u = src_id_to_uuid.get(ref, {}).get(val)
            if u is not None and u in dst_uuid_to_id.get(ref, {}):
                return dst_uuid_to_id[ref][u]
        # a link into a table the file carries must land on a row of the file;
        # keeping the raw number would tie it to whatever has that id here
        if val not in (None, 0, "") and any(ref in tables_in for ref in refs):
            problems.append(f"{where} points to {'/'.join(sorted(refs))} id {val}, which is not in the file")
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
                        vals[col] = remap_val(links[col], vals[col], f"{t} row {row.get('id')} ({col})")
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
    report["_problems"] = problems
    return report
