"""What is set on the Role Access Matrix is saved, and is what each role then gets."""
from __future__ import annotations

import re
from urllib.parse import urlencode

import pytest
from sqlalchemy import delete, select

from optiflow.models import AccessRule
from optiflow.routers.settings_rt import ROLES
from optiflow.services import access
from optiflow.templates_ctx import screens
from test_counter_workflows import _admin
from test_visit_flow import _db, _login


@pytest.fixture(autouse=True)
def _no_rules():
    def clear():
        with _db() as db:
            db.execute(delete(AccessRule))
            db.commit()
        access.refresh()
    clear()
    yield
    clear()


def _rules() -> dict:
    with _db() as db:
        return {(r.role, r.path): r.allowed for r in db.execute(select(AccessRule)).scalars()}


def _user(role: str):
    return _login(f"matrix_{role}", role, shop_id=None)


def _cells(page: str) -> dict[str, str]:
    """Every select of the page with its chosen value: what a browser sends."""
    return {name: re.search(r'value="(\w*)" selected', body).group(1)
            for name, body in re.findall(r'<select name="(access-[^"]+)"(.*?)</select>', page, re.S)}


def _save(client, cells: dict[str, str]):
    """Encoded as a browser does it, with every line break sent as CR LF."""
    body = urlencode({k: v.replace("\n", "\r\n") for k, v in cells.items()})
    return client.post("/access", content=body, headers={"content-type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def test_a_screen_switched_on_for_head_office_is_saved_and_opens():
    admin, ho = _admin(), _user("head_office")
    assert ho.get("/sync").status_code == 403
    cells = _cells(admin.get("/access").text)
    assert cells["access-head_office__/sync"] == ""
    r = _save(admin, {**cells, "access-head_office__/sync": "on"})   # the whole page, as without scripts
    assert r.headers["location"] == "/access?saved=1"
    assert _rules() == {("head_office", "/sync"): True}
    page = admin.get("/access?saved=1").text
    assert "1 change saved" in page and _cells(page)["access-head_office__/sync"] == "on"
    sync = ho.get("/sync")
    assert sync.status_code == 200 and '"path": "/sync"' in sync.text
    # and back to the default
    _save(admin, {"access-head_office__/sync": ""})
    assert _rules() == {} and ho.get("/sync").status_code == 403


def test_head_office_manages_the_shops_unless_it_is_switched_off():
    admin, ho, manager = _admin(), _user("head_office"), _user("manager")
    page = ho.get("/shops").text
    assert 'action="/shops"' in page and "/shops/1/edit" in page and '"path": "/shops"' in page
    assert "Sync token" not in page                       # connects a shop computer: the administrator's
    assert ho.get("/shops/1/edit").status_code == 200
    # a branch manager looks only
    page = manager.get("/shops").text
    assert 'action="/shops"' not in page and "/shops/1/edit" not in page and "Stock bought" not in page
    assert manager.post("/shops", data={"name": "Sneaky", "kind": "branch", "supply_rate": "0"}).status_code == 403
    assert manager.get("/shops/1/edit").status_code == 403
    _save(admin, {"access-head_office__/shops": "off"})
    assert ho.get("/shops").status_code == 403
    assert ho.post("/shops", data={"name": "Sneaky", "kind": "branch", "supply_rate": "0"}).status_code == 403


def test_only_the_cells_sent_are_changed():
    admin = _admin()
    _save(admin, {"access-cashier__/reports": "on", "access-manager__/pos": "off"})
    _save(admin, {"access-cashier__/reports": ""})     # another admin, with an older page
    assert _rules() == {("manager", "/pos"): False}
    assert _save(admin, {}).headers["location"] == "/access?saved=0"
    assert "Nothing was changed" in admin.get("/access?saved=0").text


@pytest.mark.parametrize("cell,value", [
    ("access-cashier__/nowhere", "on"), ("access-nobody__/pos", "on"), ("access-admin__/pos", "off"),
    ("access-cashier__/pos", "maybe"), ("access-cashier__/settings", "on"), ("access-head_office__/users", "on"),
    ("access-doctor__/exams/new", "on")])
def test_a_cell_that_cannot_be_set_is_refused_and_nothing_is_saved(cell, value):
    r = _save(_admin(), {"access-cashier__/reports": "on", cell: value})
    assert r.status_code == 400 and "Nothing was saved" in r.text
    assert _rules() == {}


def test_only_an_admin_sees_or_changes_the_matrix():
    manager = _user("manager")
    assert manager.get("/access").status_code == 403
    assert _save(manager, {"access-manager__/accounting": "on"}).status_code == 403
    assert _rules() == {}


def test_every_role_is_on_the_matrix_and_fixed_cells_have_no_switch():
    cells = _cells(_admin().get("/access").text)
    assert {c[len("access-"):].split("__")[0] for c in cells} == set(ROLES) and "doctor" in ROLES
    assert not [c for c in cells if c.endswith(("__/settings", "__/users", "__/access", "__/portability"))]
    assert "access-doctor__/exams/new" not in cells and "access-cashier__/exams/new" in cells


def test_a_rule_left_on_an_admin_screen_opens_nothing():
    with _db() as db:
        access.set_rule(db, "cashier", "/users", True)
        db.commit()
    access.refresh()
    assert not access.allowed("cashier", "/users") and _user("cashier").get("/users").status_code == 403


@pytest.mark.parametrize("role", ROLES)
def test_every_switch_does_what_it_says(role):
    """Default, On and Off for every screen: the page opens or not, as shown, and On puts it in the menu."""
    client, wrong = _user(role), []
    for s in screens():
        path = s["path"]
        if access.locked(role, path):
            continue
        for state, opens in ((None, access.default_allowed(role, path)), (True, True), (False, False)):
            with _db() as db:
                access.save(db, {(role, path): state})
            r = client.get(path, follow_redirects=False)
            if r.status_code != (200 if opens else 403):
                wrong.append((path, state, r.status_code))
            elif state and path != "/track" and f'"path": "{path}"' not in r.text:   # /track has no menu
                wrong.append((path, "not in the menu"))
        with _db() as db:
            access.save(db, {(role, path): None})
    assert wrong == []


def test_a_granted_screen_brings_nothing_else():
    cashier = _user("cashier")
    with _db() as db:
        access.save(db, {("cashier", "/accounting/journal"): True, ("cashier", "/shops"): True})
    assert cashier.get("/accounting/journal").status_code == 200
    for path in ("/accounting", "/vouchers", "/coa", "/reports", "/sync", "/settings", "/reports/builder"):
        assert cashier.get(path).status_code == 403, path


def test_two_rows_for_one_cell_count_as_the_newest_and_are_tidied():
    with _db() as db:   # a restored backup can leave this
        db.add_all([AccessRule(role="cashier", path="/reports", allowed=True),
                    AccessRule(role="cashier", path="/reports", allowed=False)])
        db.commit()
    access.refresh()
    assert not access.allowed("cashier", "/reports")
    admin = _admin()
    assert admin.get("/access").status_code == 200
    assert _save(admin, {"access-cashier__/reports": "on"}).status_code == 303
    with _db() as db:
        assert [r.allowed for r in db.execute(select(AccessRule)).scalars()] == [True]


def test_rules_stay_in_force_when_the_database_cannot_be_read(monkeypatch):
    with _db() as db:
        access.save(db, {("cashier", "/pos"): False})
    assert not access.allowed("cashier", "/pos")
    access.refresh()

    def broken(_db):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(access, "_read", broken)
    assert not access.allowed("cashier", "/pos")


def test_someone_whose_first_screen_is_closed_lands_on_one_that_opens():
    cashier = _user("cashier")
    with _db() as db:
        access.save(db, {("cashier", "/dashboard"): False})
    to = cashier.get("/", follow_redirects=False).headers["location"]
    assert to != "/dashboard" and cashier.get(to).status_code == 200
    refused = cashier.get("/dashboard", headers={"accept": "text/html"})
    assert refused.status_code == 403 and "Role Access Matrix" in refused.text and '"path": "/pos"' in refused.text


def test_the_same_change_made_again_later_is_saved_again():
    """The page's mark differs each time, so services/once.py never takes a new save for a repeat."""
    admin = _admin()
    marks = {re.search(r'name="shown" value="(\w+)"', admin.get("/access").text).group(1) for _ in range(2)}
    assert len(marks) == 2 and admin.get("/access").headers["cache-control"] == "no-store"
