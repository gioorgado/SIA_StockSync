"""Test 19: one Portal, a menu that follows the role. Plus a full checkout through the pages."""
import re

from fastapi.testclient import TestClient

import portal.app as portal_app
from tests.conftest import login

# The Cashier, Stock Clerk, and Technician have everything on their Dashboard; the Manager has six sections.
EXPECTED_MENU = {
    "cashier": ["Dashboard"],
    "clerk": ["Dashboard"],
    "technician": ["Dashboard"],
    "manager": ["Dashboard", "Sales", "Stock", "Purchasing", "Equipment", "Admin"],
}
# What each role's dashboard shows
EXPECTED_DASHBOARD = {
    "cashier": ["Cart", "Products", "My recent sales"],
    "clerk": ["Stock problems", "Stock levels"],
    "technician": ["Equipment", "Alerts", "Register a device"],
    "manager": ["Sales today", "Items low on stock", "Open purchase orders", "Equipment at high risk"],
}


def menu_labels(html: str) -> list[str]:
    menu = html.split('<ul class="menu">', 1)[1].split("</ul>", 1)[0]
    return re.findall(r'<span>([^<]+)</span></a>', menu)


def client_for(username: str) -> TestClient:
    client = TestClient(portal_app.app, follow_redirects=False)
    login(client, username)
    return client


def test_19_each_role_sees_only_its_menu_and_area(system):
    for username, labels in EXPECTED_MENU.items():
        client = client_for(username)
        r = client.get("/")
        assert r.status_code == 200, (username, r.text[:300])
        assert menu_labels(r.text) == labels, username
        for text in EXPECTED_DASHBOARD[username]:
            assert text in r.text, (username, text)
    clerk = client_for("clerk")
    assert clerk.get("/stock").status_code == 200  # the same area, by its own address
    for url in ["/sales", "/purchasing", "/equipment", "/admin"]:
        assert clerk.get(url).status_code == 403, url
    cashier = client_for("cashier")
    assert cashier.get("/stock").status_code == 403
    assert cashier.post("/admin/users", data={"username": "x"}).status_code == 403
    technician = client_for("technician")
    assert technician.get("/equipment/settings").status_code == 403


def test_wrong_password_and_every_page_renders_for_the_manager(system):
    client = TestClient(portal_app.app, follow_redirects=False)
    r = client.post("/login", data={"username": "manager", "password": "nope", "next": "/"})
    assert "Wrong username or password" in r.text
    login(client, "manager")
    for url in ["/", "/sales", "/stock", "/stock/import", "/stock/items/SKU-2040", "/stock?problems=ALL", "/purchasing",
                "/purchasing?status=SENT", "/equipment", "/equipment/devices/EQ-POS-01", "/equipment/settings",
                "/admin"]:
        assert client.get(url).status_code == 200, url


def test_checkout_through_the_portal_reaches_inventory_and_supplier(system):
    client = client_for("cashier")
    client.post("/sales/cart/add", data={"sku": "sku-2040", "quantity": "1"})
    client.post("/sales/cart/add", data={"sku": "SKU-1001", "quantity": "2"})
    page = client.get("/").text
    assert "Instant Noodles" in page and "2.80" in page
    r = client.post("/sales/checkout")
    assert r.status_code == 303 and r.headers["location"].startswith("/sales/receipt/")
    receipt = client.get(r.headers["location"]).text
    assert "S-000001" in receipt and "2.80" in receipt
    assert "Synced" in client.get("/").text
    # the chain: noodles hit the threshold, a PO was created and emailed
    assert len(system.mail.sent) == 1 and "SKU-2040" in system.mail.sent[0]["subject"]
    manager = client_for("manager")
    assert "PO-0001" in manager.get("/purchasing").text
    overview = manager.get("/").text
    assert "Sales this week" in overview and "Top sellers today" in overview and "Instant Noodles" in overview
    summary = system.pos.get("/api/v1/sales/summary", headers={"X-API-Key": "k-portal", "X-User": "cashier",
                                                              "X-Role": "Cashier"}).json()
    assert summary["today"] == {"count": 1, "total": 2.8, "items": 3} and len(summary["days"]) == 7


def test_device_page_draws_the_score_chart(system):
    from tests.test_services import reading
    for errors in (2, 4, 9):
        reading(system, "EQ-PRN-01", {"printerErrors24h": errors})
    page = client_for("technician").get("/equipment/devices/EQ-PRN-01").text
    assert "<polyline" in page and page.count('class="dot"') == 3
    assert "High risk" in page


def test_service_down_shows_friendly_page(system):
    clerk = client_for("clerk")
    system.net.down.add("inventory")
    r = clerk.get("/")
    assert r.status_code == 503 and "Inventory is unavailable" in r.text
    manager = client_for("manager")
    page = manager.get("/").text
    assert "Inventory unavailable" in page and "Inventory down" in page  # the rest of the dashboard still works
