"""Searching a customer by name: every match is offered, the best first, on every screen that asks for one."""
from __future__ import annotations

import re

import pytest

from optiflow.models import Customer, Patient
from test_counter_workflows import _admin
from test_visit_flow import _db


@pytest.fixture(scope="module", autouse=True)
def people():
    _admin()
    with _db() as db:
        for i in range(12):
            db.add(Customer(name=f"Quillon Person {i:02}", phone=f"90001000{i:02}"))
        db.add(Customer(name="Abel Quillon", phone="9000200001"))
        db.add(Customer(name="Tranquillon House", phone="9000200002"))
        db.add(Customer(name="Quillon Gone", phone="9000200003", active=False))
        family = Customer(name="Mariam Xavier", phone="9000200004", place="Kochi")
        db.add(family)
        db.flush()
        db.add_all([Patient(customer_id=family.id, name="Mariam Xavier", relation="self", mrd_no="MRD-CF1"),
                    Patient(customer_id=family.id, name="Quillon Junior", relation="child", mrd_no="MRD-CF2")])
        db.commit()


def _search(q: str) -> list[dict]:
    return _admin().get("/api/customers/search", params={"q": q}).json()


def test_every_match_is_listed_best_first():
    names = [c["name"] for c in _search("quillon")]
    assert names[:12] == [f"Quillon Person {i:02}" for i in range(12)]      # more than the old 8
    assert names[12:] == ["Abel Quillon", "Tranquillon House", "Mariam Xavier"]   # inactive ones are left out


def test_words_match_in_any_order_and_family_members_are_found():
    assert [c["name"] for c in _search("quillon abel")] == ["Abel Quillon"]
    (hit,) = _search("quillon jun")
    assert (hit["name"], hit["who"]) == ("Mariam Xavier", ["Quillon Junior"])
    assert _search("Mariam")[0]["who"] == []
    assert _search("%") == [] and _search("  ") == []


def test_the_eye_test_searches_people_by_name():
    hits = _admin().get("/api/patients/search", params={"by": "name", "q": "quillon"}).json()
    assert [h["name"] for h in hits] == ["Quillon Junior"] and hits[0]["holder"] == "Mariam Xavier"
    # an account holder's name brings the whole family
    hits = _admin().get("/api/patients/search", params={"by": "name", "q": "xavier mariam"}).json()
    assert [h["name"] for h in hits] == ["Mariam Xavier", "Quillon Junior"]


def test_list_pages_find_the_same_people():
    client = _admin()
    page = client.get("/customers", params={"q": "quillon junior"}).text
    assert "Mariam Xavier" in page and "Abel Quillon" not in page
    page = client.get("/search", params={"q": "quillon"}).text
    assert page.count("Quillon Person") == 12 and "Mariam Xavier" in page
    assert client.get("/orders", params={"q": "quillon"}).status_code == 200


@pytest.mark.parametrize("path,needed", [
    ("/appointments", True), ("/appointments/day", True), ("/lab/jobs", True), ("/service/tickets", True),
    ("/insurance", True), ("/advances", True), ("/subscriptions", True), ("/messages", True), ("/feedback", True),
    ("/referrals", True), ("/prescriptions/new", True), ("/quotations/new", False), ("/tasks", False),
    ("/recommendations", False), ("/tryon", False), ("/vouchers/new", False)])
def test_customer_boxes_are_searchable_and_start_with_nobody(path, needed):
    page = _admin().get(path)
    assert page.status_code == 200
    boxes = re.findall(r'<select name="(?:customer|customer_id|referrer_id|referred_id|party_customer)".*?</select>', page.text, re.S)
    assert boxes
    for box in boxes:
        tag = box[:box.index(">")]
        assert 'class="ss"' in tag and ("required" in tag) == needed
        assert "Abel Quillon · 9000200001" in box and " selected" not in box


def test_a_customer_handed_to_the_page_is_picked():
    cid = _search("quillon abel")[0]["id"]
    page = _admin().get(f"/appointments?customer_id={cid}").text
    assert f'<option value="{cid}" selected>' in page
