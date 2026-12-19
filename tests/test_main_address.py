"""The address a shop computer types to reach the main computer."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from optiflow.routers import setup_rt, sync_rt


@pytest.mark.parametrize("typed, used", [
    ("100.101.102.103", "http://100.101.102.103:8001"),
    ("http://100.101.102.103:8001/", "http://100.101.102.103:8001"),
    ("http://100.101.102.103:8001/login", "http://100.101.102.103:8001"),
    ("https://main.tail1.ts.net", "https://main.tail1.ts.net"),
    ("https://main.tail1.ts.net/sync", "https://main.tail1.ts.net"),
    ("https://main.tail1.ts.net:443", "https://main.tail1.ts.net:443"),
    ("", ""),
])
def test_what_people_type(typed, used):
    assert setup_rt._main_address(typed) == used


def _tailscale(monkeypatch, serve):
    def run(cmd, **kw):
        return SimpleNamespace(stdout="100.1.2.3\n" if cmd[1] == "ip" else json.dumps(serve))
    monkeypatch.setattr(subprocess, "run", run)


SERVED = {"Web": {"main.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8001"}}},
                  "other.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9000"}}}}}


def test_only_the_tailscale_name_is_offered_when_the_port_is_closed_to_others(monkeypatch):
    _tailscale(monkeypatch, SERVED)
    monkeypatch.setattr(sync_rt, "_answers", lambda ip, port: False)
    assert [a["url"] for a in sync_rt._addresses(8001)] == ["https://main.tail1.ts.net"]


def test_the_plain_address_is_offered_when_it_answers(monkeypatch):
    _tailscale(monkeypatch, {})
    monkeypatch.setattr(sync_rt, "_answers", lambda ip, port: True)
    assert "http://100.1.2.3:8001" in [a["url"] for a in sync_rt._addresses(8001)]
