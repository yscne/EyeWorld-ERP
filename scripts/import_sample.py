#!/usr/bin/env python3
"""CLI for the Silvan Eye World sample-data import.

Usage:
  python3 scripts/import_sample.py [--dry-run] [--db PATH]

Runs against the configured OPTIFLOW_DB (or --db), importing
data/optiflow_migration.xlsx under the locked migration decisions.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="stage and reconcile only; commit nothing")
    ap.add_argument("--db", default="",
                    help="override the database path (defaults to OPTIFLOW_DB)")
    args = ap.parse_args()

    if args.db:
        os.environ["OPTIFLOW_DB"] = args.db

    from optiflow import db
    from optiflow.db import get_sessionmaker
    from optiflow.models import Base
    from optiflow.services import sample_import

    if not sample_import.XLSX.exists():
        print(f"workbook not found: {sample_import.XLSX}", file=sys.stderr)
        return 2

    Base.metadata.create_all(db.get_engine("main"))
    S = get_sessionmaker("main")
    db = S()
    try:
        exp = sample_import.expectations()
        print("control totals:", exp)
        if args.dry_run:
            rep = sample_import.run(db, dry_run=True)
            print("dry-run report:", rep)
            db.rollback()
            return 0
        rep = sample_import.run(db)
        db.commit()
        print("import report:")
        if rep.get("noop"):
            print("  already imported (noop)")
        for k, v in rep.get("created", {}).items():
            print(f"  {k}: {v}")
        if rep.get("warnings"):
            print(f"warnings ({len(rep['warnings'])}):")
            for w in rep["warnings"][:20]:
                print("  -", w)
        print("OK")
        return 0
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"IMPORT FAILED: {exc}", file=sys.stderr)
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
