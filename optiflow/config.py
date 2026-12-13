"""OptiFlow configuration loader.

App identity (shop name / logo) is read from config.yaml on every access so a
restart after editing the file (or setting OPTIFLOW_* env vars) picks it up.
"""
import os
import secrets
import sys
from pathlib import Path

import yaml

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = BASE_DIR
DATA_DIR = Path(os.environ.get("OPTIFLOW_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Keep engines/seed alongside active DATA_DIR so macOS .app / custom data dirs stay writable.
ROOT_DATA = DATA_DIR

_config_cache: dict | None = None


def _config_path() -> Path:
    return Path(os.environ.get("OPTIFLOW_CONFIG", BASE_DIR / "config.yaml"))


def load_config(force: bool = False) -> dict:
    """Load (and lightly cache) config.yaml. force=True re-reads from disk."""
    global _config_cache
    if _config_cache is None or force:
        path = _config_path()
        if path.exists():
            raw = yaml.safe_load(path.read_text()) or {}
        else:
            raw = {}
        _config_cache = raw
    return _config_cache


def app_identity(force: bool = False) -> dict:
    cfg = load_config(force)
    app_cfg = cfg.get("app") or {}
    default_name = "OptiFlow Shop" if mode() == "shop" else "OptiFlow HQ"
    return {
        "name": os.environ.get("OPTIFLOW_APP_NAME", app_cfg.get("name", default_name)),
        "logo": os.environ.get("OPTIFLOW_APP_LOGO", app_cfg.get("logo", "/static/logo.svg")),
        "tagline": os.environ.get("OPTIFLOW_APP_TAGLINE", app_cfg.get("tagline", "Optical Retail Suite")),
    }


def bg_theme() -> dict:
    """Optional decorative background: an image (with independent opacity) and
    a tint veil over the built-in gradient mesh. Config keys under `ui:`,
    env vars OPTIFLOW_BG_IMAGE / OPTIFLOW_BG_IMAGE_OPACITY / OPTIFLOW_BG_TINT."""
    cfg = load_config()
    ui = cfg.get("ui") or {}
    img = os.environ.get("OPTIFLOW_BG_IMAGE", ui.get("bg_image") or "")
    op = os.environ.get("OPTIFLOW_BG_IMAGE_OPACITY", ui.get("bg_image_opacity", 0.28))
    tint = os.environ.get("OPTIFLOW_BG_TINT", ui.get("bg_tint", 0.82))
    try:
        op = max(0.0, min(1.0, float(op)))
        tint = max(0.0, min(1.0, float(tint)))
    except (TypeError, ValueError):
        op, tint = 0.28, 0.82
    return {"image": img, "image_opacity": op, "tint": tint}


def mode() -> str:
    cfg = load_config()
    return os.environ.get("OPTIFLOW_MODE", cfg.get("mode", "hq")).lower()


def seed_mode() -> str:
    """Seed flavour: 'clean' (no sample products), 'demo' (feature-suite
    catalog) or 'sample' (imported Silvan Eye World data). Sample is a no-op
    on an already-imported DB."""
    return os.environ.get("OPTIFLOW_SEED", "clean").strip().lower()


def is_shop() -> bool:
    return mode() == "shop"


def sync_config() -> dict:
    cfg = load_config()
    sc = dict(cfg.get("sync") or {})
    # env overrides for container deployments
    if os.environ.get("OPTIFLOW_CENTRAL_URL"):
        sc["central_url"] = os.environ["OPTIFLOW_CENTRAL_URL"]
    if os.environ.get("OPTIFLOW_SHOP_TOKEN"):
        sc["token"] = os.environ["OPTIFLOW_SHOP_TOKEN"]
    if os.environ.get("OPTIFLOW_SHOP_ID"):
        sc["shop_id"] = os.environ["OPTIFLOW_SHOP_ID"]
    if os.environ.get("OPTIFLOW_SYNC_NODE"):
        sc["node"] = int(os.environ["OPTIFLOW_SYNC_NODE"])
    if os.environ.get("OPTIFLOW_SYNC_INTERVAL"):
        sc["interval_sec"] = int(os.environ["OPTIFLOW_SYNC_INTERVAL"])
    return sc


def new_secret() -> str:
    return secrets.token_hex(32)


def secret_key() -> str:
    cfg = load_config()
    sk = os.environ.get("OPTIFLOW_SECRET_KEY", (cfg.get("security") or {}).get("secret_key"))
    if not sk or sk == "optiflow-dev-secret-change-me":
        key_file = DATA_DIR / ".secret_key"
        if key_file.exists():
            return key_file.read_text().strip()
        sk = new_secret()
        try:
            key_file.write_text(sk)
            os.chmod(key_file, 0o600)
        except OSError:
            pass
    return sk


def db_path() -> Path:
    """Node database file (HQ or shop depending on mode)."""
    p = os.environ.get("OPTIFLOW_DB", str(DATA_DIR / f"optiflow_{mode()}.db"))
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    return Path(p)


def engine_path() -> Path:
    p = ROOT_DATA / "engines.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def seed_user() -> dict:
    cfg = load_config()
    su = cfg.get("seed_user") or {}
    return {
        "username": su.get("username", "admin"),
        "password": su.get("password", "admin123"),
        "full_name": su.get("full_name", "Administrator"),
    }
