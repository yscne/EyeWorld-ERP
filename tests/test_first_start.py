"""A new computer asks first whether it is the main computer or a shop computer."""
import pytest
from fastapi.testclient import TestClient

from optiflow.main import app
from optiflow.routers import setup_rt


@pytest.fixture
def new_computer(monkeypatch):
    monkeypatch.setattr(setup_rt, "setup_needed", lambda: True)
    return TestClient(app, headers={"accept": "text/html"})


def test_signing_in_from_a_page_left_open_leads_to_the_question(new_computer):
    r = new_computer.post("/login", data={"username": "admin", "password": "OptiFlow#Admin1"})
    assert (r.status_code, r.request.method, r.url.path) == (200, "GET", "/setup")
    assert "Set up this computer" in r.text


@pytest.mark.parametrize("path", ["/setup/shop", "/setup/main"])
def test_reloading_after_a_setup_button_starts_over(new_computer, path):
    r = new_computer.get(path)
    assert (r.status_code, r.url.path) == (200, "/setup")


def test_reloading_the_pairing_page_once_set_up_opens_sign_in(monkeypatch):
    monkeypatch.setattr(setup_rt, "setup_needed", lambda: False)
    r = TestClient(app, headers={"accept": "text/html"}).get("/setup/shop")
    assert (r.status_code, r.url.path) == (200, "/login")


def test_the_program_says_its_version():
    """The app window compares it with the releases, and a shop with its main computer."""
    import re
    import optiflow
    assert re.fullmatch(r"\d+\.\d+\.\d+", optiflow.__version__)
    assert TestClient(app).get("/healthz").json()["version"] == optiflow.__version__
