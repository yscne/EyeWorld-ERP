"""Which computer this is, and whether it can reach the main computer.

The main computer (mode "hq") holds the company's data and is the admin. Each
shop computer (mode "shop") keeps a full copy, works on its own when the
network is down, and swaps changes with the main computer every few seconds
when it is up.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from fastapi import HTTPException

from .. import config

# a shop computer counts as online for this long after its last good contact
ONLINE_FOR = timedelta(seconds=75)

_state_lock = threading.Lock()
_state: dict = {"last_ok": None, "last_try": None, "error": "", "waiting": 0, "seen": {}}


def is_shop() -> bool:
    return config.is_shop()


def shop_code() -> str:
    """This computer's shop code (SH02); "HQ" on the main computer."""
    if not is_shop():
        return "HQ"
    return str(config.sync_config().get("shop_id") or "SHOP").upper()


def node_number() -> int:
    """0 on the main computer; on a shop computer, its shop's id at the main
    computer. It picks the block of record ids this computer hands out."""
    if not is_shop():
        return 0
    try:
        return max(int(config.sync_config().get("node") or 0), 0)
    except (TypeError, ValueError):
        return 0


def paired() -> bool:
    sc = config.sync_config()
    return is_shop() and bool(sc.get("central_url")) and bool(sc.get("token"))


def main_url() -> str:
    return str(config.sync_config().get("central_url") or "").rstrip("/")


# ------------------------------------------------------------------ status
def note_ok(waiting: int = 0) -> None:
    with _state_lock:
        now = datetime.utcnow()
        _state.update(last_ok=now, last_try=now, error="", waiting=waiting)


def note_fail(error: str, waiting: int | None = None) -> None:
    with _state_lock:
        _state["last_try"] = datetime.utcnow()
        _state["error"] = (error or "")[:200]
        if waiting is not None:
            _state["waiting"] = waiting


def note_seen(code: str, waiting: int = 0) -> None:
    """The main computer heard from a shop computer."""
    with _state_lock:
        _state["seen"][code] = {"at": datetime.utcnow(), "waiting": waiting}


def seen() -> dict:
    with _state_lock:
        return dict(_state["seen"])


def online() -> bool:
    if not is_shop():
        return True
    with _state_lock:
        last, tried = _state["last_ok"], _state["last_try"]
    # the last try must have worked, and recently
    return bool(last and tried and last >= tried and datetime.utcnow() - last < ONLINE_FOR)


def status() -> dict:
    with _state_lock:
        st = dict(_state)
    st.pop("seen", None)
    return {"shop": is_shop(), "paired": paired(), "online": online(), "code": shop_code(),
            "main_url": main_url(), **st}


def require_main(what: str) -> None:
    """Refuse an action that is only safe while the main computer can be reached."""
    if is_shop() and not online():
        raise HTTPException(409, f"{what} needs the connection to the main computer, and it is down right now. "
                                 "Everything else keeps working; try this again when the connection is back.")


class MainOnly(Exception):
    """A shop computer tried to change something only the main computer may change."""

    def __init__(self, table: str):
        self.table = table
        super().__init__(f"{WHAT.get(table, table.replace('_', ' '))} can only be changed on the main computer.")


WHAT = {
    "products": "Products and prices", "brands": "Brands", "categories": "Categories",
    "accounts": "Ledger accounts", "shops": "Shops", "users": "User accounts",
    "suppliers": "Suppliers", "tax_rates": "Tax rates", "role_permissions": "Role access",
}
