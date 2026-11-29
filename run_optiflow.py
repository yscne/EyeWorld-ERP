"""Standalone entry point for OptiFlow.exe (PyInstaller) and local CLI runs.

Keeps config.yaml and data/*.db next to OptiFlow.exe so upgrading the .exe
never touches the shop's database or settings.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn


def _runtime_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def main() -> None:
    base = _runtime_dir()
    ap = argparse.ArgumentParser(description="OptiFlow Optical Retail ERP Server")
    ap.add_argument("--host", default=os.environ.get("OPTIFLOW_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("OPTIFLOW_PORT", "8001")))
    ap.add_argument("--mode", choices=["hq", "shop"], default=os.environ.get("OPTIFLOW_MODE"))
    ap.add_argument("--config", default=os.environ.get("OPTIFLOW_CONFIG"))
    args = ap.parse_args()

    if args.mode:
        os.environ["OPTIFLOW_MODE"] = args.mode
    if args.config:
        os.environ["OPTIFLOW_CONFIG"] = str(Path(args.config).resolve())
    else:
        default_cfg = base / ("config-shop.yaml" if args.mode == "shop" else "config.yaml")
        if default_cfg.exists():
            os.environ["OPTIFLOW_CONFIG"] = str(default_cfg)

    os.environ.setdefault("OPTIFLOW_DATA_DIR", str(base / "data"))
    (base / "data").mkdir(parents=True, exist_ok=True)

    from optiflow.main import app

    print(f"[OptiFlow] Running in {os.environ.get('OPTIFLOW_MODE', 'config')} mode on http://{args.host}:{args.port}")
    print(f"[OptiFlow] Data directory: {os.environ['OPTIFLOW_DATA_DIR']}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
