"""Runs all five apps in one process. Calls between apps go to the right TestClient instead of the network."""
import os
import tempfile

TMP = tempfile.mkdtemp(prefix="stocksync-tests-")
os.environ.update({
    "SESSION_SECRET": "test-session-secret",
    "PORTAL_API_KEY": "k-portal", "INVENTORY_API_KEY": "k-inventory",
    "SUPPLIER_API_KEY": "k-supplier", "EQUIPMENT_API_KEY": "k-equipment",
    "POS_URL": "http://pos.test", "INVENTORY_URL": "http://inventory.test",
    "SUPPLIER_URL": "http://supplier.test", "EQUIPMENT_URL": "http://equipment.test",
    "SMTP_HOST": "", "STORE_NAME": "Test Mart", "STORE_CONTACT_EMAIL": "owner@test.test",
    "MAINTENANCE_EMAIL": "tech@test.test", "MANAGER_EMAIL": "manager@test.test",
    "DEFAULT_REORDER_THRESHOLD": "5", "DEFAULT_REORDER_QUANTITY": "20",
    **{f"SEED_{r}_PASSWORD": "12345678" for r in ["MANAGER", "CASHIER", "CLERK", "TECHNICIAN"]},
    **{f"{a.upper()}_DB": os.path.join(TMP, f"{a}.db") for a in ["portal", "pos", "inventory", "supplier", "equipment"]},
})

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from common import http, mailer  # noqa: E402
import equipment.app as equipment_app  # noqa: E402
import inventory.app as inventory_app  # noqa: E402
import portal.app as portal_app  # noqa: E402
import pos.app as pos_app  # noqa: E402
import supplier.app as supplier_app  # noqa: E402
import seed  # noqa: E402

MODULES = {"portal": portal_app, "pos": pos_app, "inventory": inventory_app, "supplier": supplier_app,
           "equipment": equipment_app}
KEYS = {"pos": "k-inventory", "inventory": "k-supplier", "telemetry": "k-equipment"}


def as_role(role: str, user: str = "tester") -> dict:
    """Headers the Portal sends when it calls a service for a logged-in user."""
    return {"X-API-Key": "k-portal", "X-User": user, "X-Role": role}


def as_service(caller: str, idempotency_key: str | None = None) -> dict:
    headers = {"X-API-Key": KEYS[caller]}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


class Network:
    """Stands in for common.http.send. Services in `down` are unreachable."""

    def __init__(self, clients):
        self.clients = clients
        self.down = set()
        self.calls = []

    def send(self, method, url, body=None, headers=None, params=None):
        for name, client in self.clients.items():
            prefix = f"http://{name}.test"
            if url.startswith(prefix):
                if name in self.down:
                    raise httpx.ConnectError(f"{name} is down")
                self.calls.append({"method": method, "url": url, "headers": dict(headers or {}), "body": body})
                r = client.request(method, url[len(prefix):], json=body, headers=headers, params=params)
                try:
                    return r.status_code, r.json()
                except ValueError:
                    return r.status_code, r.text
        raise httpx.ConnectError(f"unknown host in {url}")


class Mailbox:
    def __init__(self):
        self.sent = []
        self.failing = False

    def send_email(self, to, subject, body):
        if self.failing:
            raise ConnectionRefusedError("SMTP server refused the connection")
        self.sent.append({"to": to, "subject": subject, "body": body})


@pytest.fixture
def system(monkeypatch):
    for module in MODULES.values():
        module.DB.reset()
    equipment_app.create_default_settings()
    seed.main()
    clients = {name: TestClient(m.app) for name, m in MODULES.items() if name != "portal"}
    net = Network(clients)
    mail = Mailbox()
    monkeypatch.setattr(http, "send", net.send)
    monkeypatch.setattr(mailer, "send_email", mail.send_email)
    portal = TestClient(portal_app.app, follow_redirects=False)

    class System:
        pass

    s = System()
    s.net, s.mail, s.portal = net, mail, portal
    s.pos, s.inventory, s.supplier, s.equipment = (clients[n] for n in ["pos", "inventory", "supplier", "equipment"])
    return s


def login(client: TestClient, username: str, password: str = "12345678"):
    r = client.post("/login", data={"username": username, "password": password, "next": "/"})
    assert r.status_code == 303, r.text
    return r
