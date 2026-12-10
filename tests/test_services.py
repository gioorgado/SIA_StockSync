"""Tests 5-18: the services and the two automatic chains."""
from datetime import timedelta

from sqlmodel import select

from common.config import iso, now
from common.outbox import EmailLog, PendingCall
from equipment.app import DB as EQ_DB, background_job as equipment_background, check_escalations
from equipment.models import Alert, Reading
from inventory.app import DB as INV_DB
from inventory.models import StockItem, StockProblem
from pos.app import DB as POS_DB, background_job as pos_background
from supplier.app import DB as SUP_DB, background_job as supplier_background
from supplier.models import PurchaseOrder
from tests.conftest import as_role, as_service

MANAGER, CASHIER = "Manager", "Cashier"


def stock(sku):
    with INV_DB.session() as s:
        return s.get(StockItem, sku).quantity


def sale_event(sale_id, items):
    return {"saleId": sale_id, "completedAt": iso(now()), "items": [{"sku": k, "quantity": q} for k, q in items]}


def sell(system, items, headers=None):
    body = {"items": [{"sku": k, "quantity": q} for k, q in items]}
    r = system.pos.post("/api/v1/sales", json=body, headers={**as_role(CASHIER, "cashier"), **(headers or {})})
    assert r.status_code == 201, r.text
    return r.json()


def purchase_orders(sku=None):
    with SUP_DB.session() as s:
        q = select(PurchaseOrder).order_by(PurchaseOrder.id)
        if sku:
            q = q.where(PurchaseOrder.sku == sku)
        return s.exec(q).all()


def reading(system, device_id, metrics, when=None, key=None):
    when = when or now()
    key = key or f"{device_id}-{when:%Y%m%dT%H%M%S%f}"
    return system.equipment.post(f"/api/v1/equipment/{device_id}/telemetry",
                                 json={"recordedAt": iso(when), "metrics": metrics},
                                 headers=as_service("telemetry", key))


def test_5_same_sale_twice_lowers_stock_once(system):
    before = stock("SKU-1001")
    body = sale_event("S-900001", [("SKU-1001", 2)])
    r1 = system.inventory.post("/api/v1/inventory/sales-events", json=body, headers=as_service("pos", "sale-S-900001"))
    r2 = system.inventory.post("/api/v1/inventory/sales-events", json=body, headers=as_service("pos", "sale-S-900001"))
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert r1.json() == r2.json()
    assert stock("SKU-1001") == before - 2


def test_6_reorder_only_at_or_below_threshold(system):
    # noodles: 6 in stock, threshold 5 -> selling 1 reaches the threshold
    r = system.inventory.post("/api/v1/inventory/sales-events", json=sale_event("S-1", [("SKU-2040", 1)]),
                              headers=as_service("pos", "k1"))
    assert r.json()["reorderTriggered"] == ["SKU-2040"]
    # water: 48 in stock, threshold 12 -> selling 1 stays above
    r = system.inventory.post("/api/v1/inventory/sales-events", json=sale_event("S-2", [("SKU-1001", 1)]),
                              headers=as_service("pos", "k2"))
    assert r.json()["reorderTriggered"] == []
    with INV_DB.session() as s:
        urls = [c.idempotency_key for c in s.exec(select(PendingCall)).all()]
    assert urls == ["reorder-SKU-2040-S-1"]


def test_7_overselling_records_negative_stock(system):
    system.inventory.post("/api/v1/inventory/sales-events", json=sale_event("S-3", [("SKU-2040", 10)]),
                          headers=as_service("pos", "k3"))
    assert stock("SKU-2040") == -4
    with INV_DB.session() as s:
        problems = s.exec(select(StockProblem).where(StockProblem.type == "NEGATIVE_STOCK")).all()
    assert len(problems) == 1
    item = system.inventory.get("/api/v1/inventory/items/SKU-2040", headers=as_role("Stock Clerk")).json()
    assert item["available"] == 0 and item["negative"]


def test_8_two_triggers_one_open_po_one_email(system):
    trigger = {"sku": "SKU-2040", "name": "Instant Noodles", "currentStock": 5, "reorderThreshold": 5,
               "suggestedQuantity": 40, "triggeredBy": "S-1", "supplierId": 2}
    r1 = system.supplier.post("/api/v1/supplier/reorder-triggers", json=trigger, headers=as_service("inventory", "a"))
    r2 = system.supplier.post("/api/v1/supplier/reorder-triggers", json={**trigger, "triggeredBy": "S-2"},
                              headers=as_service("inventory", "b"))
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert r1.json()["poId"] == r2.json()["poId"]
    assert len(purchase_orders("SKU-2040")) == 1
    assert len(system.mail.sent) == 1
    assert system.mail.sent[0]["subject"] == "Purchase Order PO-0001 – SKU-2040"
    assert purchase_orders()[0].status == "SENT"


def test_9_invalid_status_change_is_409(system):
    system.mail.failing = True  # keep the PO in CREATED
    trigger = {"sku": "SKU-2040", "currentStock": 5, "reorderThreshold": 5, "suggestedQuantity": 40,
               "triggeredBy": "S-1", "supplierId": 2}
    po_id = system.supplier.post("/api/v1/supplier/reorder-triggers", json=trigger,
                                 headers=as_service("inventory", "c")).json()["poId"]
    r = system.supplier.patch(f"/api/v1/supplier/purchase-orders/{po_id}", json={"status": "CONFIRMED"},
                              headers=as_role("Manager"))
    assert r.status_code == 409
    assert "error" in r.json()


def test_10_failing_smtp_leaves_po_created_and_email_failed_after_5_tries(system):
    system.mail.failing = True
    trigger = {"sku": "SKU-2040", "currentStock": 5, "reorderThreshold": 5, "suggestedQuantity": 40,
               "triggeredBy": "S-1", "supplierId": 2}
    system.supplier.post("/api/v1/supplier/reorder-triggers", json=trigger, headers=as_service("inventory", "d"))
    for _ in range(3):
        supplier_background()
    with SUP_DB.session() as s:
        assert s.exec(select(EmailLog)).one().status == "QUEUED"  # 4 tries so far
    supplier_background()
    supplier_background()  # nothing left to try
    with SUP_DB.session() as s:
        email = s.exec(select(EmailLog)).one()
        assert (email.status, email.attempts) == ("FAILED", 5)
    assert purchase_orders()[0].status == "CREATED"


def test_11_alert_email_escalation_and_maintenance(system):
    assert reading(system, "EQ-PRN-01", {"printerErrors24h": 9}).status_code == 202
    with EQ_DB.session() as s:
        alert = s.exec(select(Alert)).one()
        assert alert.status == "NOTIFIED"
        alert_id = alert.id
    assert len(system.mail.sent) == 1 and system.mail.sent[0]["to"] == "tech@test.test"
    assert "Check the printer head" in system.mail.sent[0]["body"]

    reading(system, "EQ-PRN-01", {"printerErrors24h": 10})
    with EQ_DB.session() as s:
        assert len(s.exec(select(Alert)).all()) == 1
    assert len(system.mail.sent) == 1

    def age_alert():
        with EQ_DB.session() as s:
            a = s.get(Alert, alert_id)
            a.last_emailed_at = now() - timedelta(hours=25)  # fake the clock
            s.commit()

    age_alert()
    equipment_background()
    assert len(system.mail.sent) == 2
    assert system.mail.sent[1]["to"] == "tech@test.test, manager@test.test"
    assert check_escalations() == []  # not again right away

    r = system.equipment.post(f"/api/v1/alerts/{alert_id}/acknowledge", headers=as_role(MANAGER, "manager"))
    assert r.status_code == 200
    assert system.equipment.post(f"/api/v1/alerts/{alert_id}/acknowledge",
                                 headers=as_role(MANAGER, "manager")).status_code == 409
    age_alert()
    equipment_background()
    assert len(system.mail.sent) == 2  # acknowledged: no more repeats

    r = system.equipment.post("/api/v1/equipment/EQ-PRN-01/maintenance-logs", json={"action": "Cleaned print head"},
                              headers=as_role(MANAGER, "manager"))
    assert r.json()["resolvedAlert"] == alert_id
    with EQ_DB.session() as s:
        assert s.get(Alert, alert_id).status == "RESOLVED"


def test_12_same_reading_twice_is_stored_once(system):
    when = now()
    r1 = reading(system, "EQ-POS-01", {"cpuTempC": 50}, when, key="EQ-POS-01-20261206T100000")
    r2 = reading(system, "EQ-POS-01", {"cpuTempC": 50}, when, key="EQ-POS-01-20261206T100000")
    assert (r1.status_code, r2.status_code) == (202, 200)
    assert r1.json()["readingId"] == r2.json()["readingId"]
    with EQ_DB.session() as s:
        assert len(s.exec(select(Reading)).all()) == 1


def test_13_sale_works_while_inventory_is_down_and_syncs_later(system):
    before = stock("SKU-1001")
    system.net.down.add("inventory")
    sale = sell(system, [("SKU-1001", 3)])
    assert sale["synced"] is False
    assert stock("SKU-1001") == before
    pos_background()  # still down: stays pending
    system.net.down.clear()
    pos_background()
    assert stock("SKU-1001") == before - 3
    with POS_DB.session() as s:
        call = s.exec(select(PendingCall)).one()
        assert call.status == "SENT" and call.attempts == 3
    r = system.pos.get(f"/api/v1/sales/{sale['id']}", headers=as_role(CASHIER, "cashier"))
    assert r.json()["synced"] is True


def test_14_security(system):
    assert system.inventory.get("/api/v1/inventory/items").status_code == 401
    assert system.inventory.get("/api/v1/inventory/items", headers={"X-API-Key": "wrong"}).status_code == 401
    assert system.inventory.get("/api/v1/inventory/items", headers={"X-API-Key": "k-portal"}).status_code == 401
    assert system.inventory.get("/api/v1/inventory/items", headers=as_role(CASHIER)).status_code == 403
    assert system.inventory.get("/api/v1/inventory/items", headers=as_service("pos")).status_code == 403
    assert system.equipment.get("/api/v1/equipment/settings", headers=as_role(CASHIER)).status_code == 403
    r = system.portal.get("/stock")
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_15_every_health_check_returns_200(system):
    for client in (system.portal, system.pos, system.inventory, system.supplier, system.equipment):
        r = client.get("/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"


def test_16_delivery_closes_po_and_allows_a_new_one(system):
    sell(system, [("SKU-2040", 1)])  # 6 -> 5: reorder
    first = purchase_orders("SKU-2040")
    assert len(first) == 1 and first[0].status == "SENT"
    code = f"PO-{first[0].id:04d}"
    r = system.inventory.post("/api/v1/inventory/items/SKU-2040/receipts", json={"quantity": 40, "poId": code},
                              headers=as_role("Stock Clerk", "clerk"))
    assert r.status_code == 201 and r.json()["quantity"] == 45
    assert purchase_orders("SKU-2040")[0].status == "RECEIVED"
    sell(system, [("SKU-2040", 40)])  # 45 -> 5: reorder again
    orders = purchase_orders("SKU-2040")
    assert [o.status for o in orders] == ["RECEIVED", "SENT"]


def test_17_product_added_in_pos_appears_in_inventory(system):
    mgr = as_role(MANAGER, "manager")
    r = system.pos.post("/api/v1/products", json={"sku": "SKU-5001", "name": "Green Tea", "price": 1.6}, headers=mgr)
    assert r.status_code == 201
    item = system.inventory.get("/api/v1/inventory/items/SKU-5001", headers=mgr).json()
    assert (item["name"], item["quantity"], item["reorderThreshold"], item["reorderQuantity"], item["supplierId"]) \
        == ("Green Tea", 0, 5, 20, None)
    system.inventory.post("/api/v1/inventory/items/SKU-5001/adjustments", json={"change": 7, "reason": "count"},
                          headers=mgr)
    system.pos.put("/api/v1/products/SKU-5001", json={"name": "Green Tea 500ml", "price": 1.7, "active": True},
                   headers=mgr)
    item = system.inventory.get("/api/v1/inventory/items/SKU-5001", headers=mgr).json()
    assert (item["name"], item["quantity"]) == ("Green Tea 500ml", 7)


def test_18_retries_keep_the_request_id(system):
    system.net.down.add("inventory")
    sell(system, [("SKU-1001", 1)], headers={"X-Correlation-ID": "sale-trace-42"})
    system.net.down.clear()
    pos_background()
    sent = [c for c in system.net.calls if c["url"].endswith("/sales-events")]
    assert len(sent) == 1
    assert sent[0]["headers"]["X-Correlation-ID"] == "sale-trace-42"
