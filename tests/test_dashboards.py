"""Role-specific dashboard data and actions, and the counter form's tab order."""
import re

import pytest

from test_visit_flow import _login
from test_counter_workflows import _admin, _till_open


@pytest.mark.parametrize("role,marker", [
    ("doctor", "Prescriptions today"), ("optometrist", "New eye test"),
    ("technician", "Print labels"), ("cashier", "My sales today"),
    ("manager", "Branch sales today"), ("head_office", "Requests waiting"),
    ("hr_officer", "Active staff"), ("accountant", "Receivables"),
])
def test_dashboard_scope_and_links(role, marker):
    client = _login("dash_" + role, role, None if role == "head_office" else 1)
    response = client.get("/dashboard")
    assert response.status_code == 200
    page = response.text
    assert marker in page
    assert "Business KPIs" not in page and "Profit snapshot" not in page and "const RAW" not in page
    if role != "cashier":
        assert "My sales today" not in page
    if role != "accountant":
        assert "Cash and bank" not in page
    links = re.findall(r'class="(?:dh-btn[^"]*|kpi-card)" href="([^"]+)"', page)
    assert len(links) >= 4
    for link in links:
        assert client.get(link, follow_redirects=False).status_code == 200, (role, link)


def test_admin_overview():
    page = _admin().get("/dashboard").text
    assert "Business KPIs" in page and "Profit snapshot" in page


def test_cashier_sees_shop_shift_and_patient_before_place():
    client = _login("dash_cashier", "cashier")
    with _till_open(1):
        page = client.get("/dashboard").text
        assert re.search(r'Till shift</div>\s*<div class="kpi-num">Open</div>', page)
    form = client.get("/orders/new").text
    assert form.index('id="custName"') < form.index('id="patientSel"') < form.index('id="custPlace"')
