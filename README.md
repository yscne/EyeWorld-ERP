# OptiFlow 2.15.0 — Deployable Package

Self-contained deployment kit for the OptiFlow optical retail suite
(FastAPI + SQLAlchemy + SQLite, single codebase, two modes: `hq` and `shop`).

## Contents

```
install.py              one-click installer (see below)
start-optiflow.bat/.sh  launchers (written by install.py with your port)
stop-optiflow.bat       Windows stop helper
optiflow/               the application (code, templates, static assets)
config.yaml             HQ node configuration template
config-shop.yaml        Shop node configuration template
requirements.txt        pinned Python dependencies
wheels/win/             34 wheels for Windows 64-bit + Python 3.12 (offline install)
wheels/linux/           34 wheels for Linux x86_64 + Python 3.12 (offline install)
wheels/pip-*.whl        pip itself (offline bootstrap)
tools/                  pip / setuptools / wheel for runtime bootstrap
runtime/                (optional) drop a Python runtime zip here — see below
data/                   created at install time; holds the SQLite database(s)
docker/                 Containerfile + docker-compose.yml (HQ + shop containers)
scripts/                utility scripts (training doc builder, sample import)
```

## Quick start (Windows, fully offline capable)

1. Copy this folder to the target machine (e.g. `C:\OptiFlow`).
2. Double-click **install.py** (or run `py install.py` in a terminal).
3. Answer **1 = HQ node** or **2 = Shop node**, accept the port.
4. Start with **start-optiflow.bat** and open `http://127.0.0.1:8001/`.
5. Log in `admin / OptiFlow#Admin1` — you will be forced to change the password.

### Python runtime on Windows

The installer resolves a runtime automatically, in this order:

1. `runtime\python.exe` if you already unpacked one,
2. any `python-3*.zip` you dropped next to install.py or into `runtime\`
   (e.g. the official embeddable package below),
3. **an automatic online download** of the embeddable runtime from python.org
   (only when the machine has internet),
4. any system Python ≥ 3.10 (a venv is created at `runtime\venv`).

Offline Windows machines without any Python: download once, anywhere:

```
https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip
```

drop the zip next to `install.py` (do not unpack), and run install.py —
it unpacks, bootstraps pip from the bundled wheel and installs everything
from `wheels\win\` without touching the network.

## Quick start (Linux x86_64)

```bash
python3 install.py --mode hq  --port 8001
# shop node:
python3 install.py --mode shop --port 8002 --central-url http://hq-host:8001
./start-optiflow.sh
```

Linux installs use the system Python 3 (≥ 3.10) in `runtime/venv` and install
from `wheels/linux/` offline.

## Docker (containerized HQ + shop)

```bash
cd docker
docker compose up -d
#   HQ:   http://localhost:8001
#   Shop: http://localhost:8002
```

The image builds from the same code; each container keeps its database in a
named volume (`/app/data`). The shop container is preconfigured to sync to the
HQ service over the compose network.

## Wheels & online gap-fill

`install.py` installs **offline first** (strictly `--no-index` from the bundled
wheels). If your platform needs a wheel that is not in the bundle, it retries
**with the network** and pulls only what is missing. Corporate networks that
quarantine some wheels (e.g. SQLAlchemy binary wheels behind Nexus IQ) are why
the Windows bundle ships the pure-python `SQLAlchemy 2.0.30` wheel — fully
compatible with the 2.0.x line used during development.

## Ports & paths

- default port 8001 (`--port` to change; launchers are rewritten by install.py)
- database: `data/optiflow_hq.db` (HQ) or `data/shop.db` (shop)
- configuration: `data/config.yaml` (copied from the mode template at install
  time; also editable live in the app under System → Settings & Company)

## Customer app

Customers sign up, order and book eye tests from their phone at `/app/`, on the web or in the Android app.
See [CUSTOMER-APP.md](CUSTOMER-APP.md).

## Upgrades

Copy the new `optiflow/` folder over the old one and re-run `install.py` —
it is idempotent. The database is never touched by the installer; use
System → Backup & Restore (port files) inside the app for data migration
between versions and nodes.
