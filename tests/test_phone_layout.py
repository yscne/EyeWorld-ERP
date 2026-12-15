"""Phones: the bottom menu per role, saves that arrive twice, and the page that connects a phone."""
from __future__ import annotations

import asyncio
import re

from sqlalchemy import func, select

from optiflow.models import Customer
from optiflow.services.once import Once
from tests.test_visit_flow import _db, _login


def _tabs(page: str) -> list[str]:
    nav = re.search(r'<nav class="phone-tabs.*?</nav>', page, re.S)
    return re.findall(r'href="([^"]+)"', nav.group(0)) if nav else []


def test_bottom_menu_follows_the_role():
    want = {"optometrist": "/exams/new", "doctor": "/exams?status=waiting", "cashier": "/pos"}
    for role, path in want.items():
        c = _login(f"phone_{role}", role)
        tabs = _tabs(c.get("/customers").text)
        assert path in tabs
        for t in tabs:  # nothing in the menu that the role cannot open
            assert c.get(t).status_code == 200, (role, t)
    assert "/pos" not in _tabs(_login("phone_doctor", "doctor").get("/customers").text)
    assert _tabs(_login("phone_admin", "admin").get("/customers").text) == []


def test_the_screen_being_looked_at_is_marked():
    c = _login("phone_doctor", "doctor")
    for url, label in (("/exams?status=waiting", "Waiting"), ("/exams", "All tests")):
        nav = re.search(r'<nav class="phone-tabs.*?</nav>', c.get(url).text, re.S).group(0)
        assert re.findall(r'aria-current="page".*?<span>(.*?)</span>', nav, re.S) == [label]


def _count(phone: str) -> int:
    with _db() as db:
        return db.scalar(select(func.count(Customer.id)).where(Customer.phone == phone))


def test_the_same_save_twice_is_kept_once():
    c = _login("phone_cashier", "cashier")
    body = {"phone": "9123450001", "name": "Sent Twice", "gender": "m", "place": "Kochi", "credit_limit": "0"}
    first = c.post("/customers/new?_once=page1-aaa", data=body, follow_redirects=False)
    again = c.post("/customers/new?_once=page1-aaa", data=body, follow_redirects=False)
    assert first.status_code == again.status_code == 303
    assert first.headers["location"] == again.headers["location"]
    assert _count("9123450001") == 1


def test_a_refused_save_can_be_corrected_and_marks_are_per_user():
    c = _login("phone_cashier", "cashier")
    bad = {"phone": "9123450002", "name": "No Place", "gender": "m", "place": "", "credit_limit": "0"}
    assert c.post("/customers/new?_once=page2-bbb", data=bad, follow_redirects=False).status_code != 303
    assert c.post("/customers/new?_once=page2-bbb", data={**bad, "place": "Kochi"}, follow_redirects=False).status_code == 303
    other = _login("phone_optometrist", "optometrist")
    assert other.post("/customers/new?_once=page2-bbb", data={**bad, "phone": "9123450003", "place": "Kochi"},
                      follow_redirects=False).status_code == 303
    assert _count("9123450002") == _count("9123450003") == 1


def test_a_second_copy_waits_for_the_first():
    async def run():
        once, key = Once(), (1, "/x", "m")
        assert await once.claim(key) is None
        second = asyncio.create_task(once.claim(key))
        await asyncio.sleep(0)
        assert not second.done()
        once.finish(key, "/done")
        return await second
    assert asyncio.run(run()) == "/done"


def test_phone_page_and_print_sheets_fit_a_phone():
    page = _login("phone_cashier", "cashier").get("/phone")
    assert page.status_code == 200 and "Use on a Phone" in page.text
    for name in ("exam_print", "rx_print", "prescription_print"):
        html = open(f"optiflow/templates/{name}.html", encoding="utf-8").read()
        assert 'name="viewport"' in html and "print_phone.css" in html
