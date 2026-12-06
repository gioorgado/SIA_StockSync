# StockSync API

All four services speak JSON. Every call needs `X-API-Key`. Calls from the Portal also send `X-User` and `X-Role`, and the service checks the role itself. `/health` needs no key.

| Header | Meaning |
|---|---|
| `X-API-Key` | `PORTAL_API_KEY` (any service), `INVENTORY_API_KEY` (POS → Inventory), `SUPPLIER_API_KEY` (Inventory → Supplier), `EQUIPMENT_API_KEY` (telemetry → Equipment) |
| `X-User`, `X-Role` | The logged-in user, sent by the Portal only |
| `Idempotency-Key` | Required on service-to-service calls; a repeat returns the saved answer with 200 |
| `X-Correlation-ID` | Optional; generated if missing, returned on every response, and passed on to the next service |

Errors are `{"error": "<message>"}` with 400 bad input, 401 no valid key, 403 not allowed, 404 not found, 409 conflict, or 503 unavailable.

Roles: **C** Cashier, **SC** Stock Clerk, **T** Technician, **M** Manager (owner; also does the purchasing).

## Every service

| Endpoint | Who | Example |
|---|---|---|
| `GET /health` | anyone | → `200 {"status": "ok", "service": "pos"}`, or 503 if the database can't be opened |

## Portal (port 8000)

Web pages only, plus `GET /health`. Login is `POST /login` (form fields `username`, `password`, `next`); logout is `POST /logout`.

## POS (port 8001)

| Endpoint | Who | Request → response |
|---|---|---|
| `GET /api/v1/products` | C, M | → `200 [{"sku": "SKU-1001", "name": "Bottled Water 500ml", "price": 0.8, "active": true}]` (`?all=true` includes inactive products: M only) |
| `POST /api/v1/products` | M | `{"sku": "SKU-5001", "name": "Green Tea", "price": 1.6}` → `201 {...product}`; 409 if the SKU exists. Also syncs the product to Inventory. |
| `PUT /api/v1/products/{sku}` | M | `{"name": "Green Tea 500ml", "price": 1.7, "active": true}` → `200 {...product}` |
| `POST /api/v1/sales` | C, M | `{"items": [{"sku": "SKU-1001", "quantity": 2}]}` → `201 {"id": 1, "saleId": "S-000001", "cashier": "cashier", "completedAt": "2026-12-06T13:20:05Z", "total": 1.6, "synced": false, "items": [{"sku": "SKU-1001", "name": "Bottled Water 500ml", "quantity": 2, "price": 0.8, "lineTotal": 1.6}]}`. 400 for an unknown SKU or quantity < 1. |
| `GET /api/v1/sales?synced=false` | C (own), M (all) | → `200 [{...sale}]` |
| `GET /api/v1/sales/summary?days=7` | C (own), M | → `200 {"days": [{"date": "2026-12-06", "count": 3, "total": 8.1}, ...], "today": {"count": 3, "total": 8.1, "items": 7}, "topSellers": [{"sku": "SKU-1001", "name": "Bottled Water 500ml", "quantity": 3, "revenue": 2.4}], "waiting": 0}` |
| `GET /api/v1/sales/{id}` | C (own), M | → `200 {...sale}` |
| `GET /api/v1/pending-calls?status=FAILED` | M | → `200 [{"id": 3, "method": "POST", "url": ".../sales-events", "status": "FAILED", "attempts": 1, "lastError": "400: ...", "correlationId": "..."}]` |
| `POST /api/v1/pending-calls/{id}/retry` | M | → `200 {"id": 3, "status": "SENT"}` |

**Calls POS makes:** `POST {INVENTORY_URL}/api/v1/inventory/sales-events` with `Idempotency-Key: sale-S-000001`, and `PUT {INVENTORY_URL}/api/v1/inventory/items/{sku}` with `Idempotency-Key: product-<sku>-<updated_at>`.

## Inventory (port 8002), under `/api/v1/inventory`

| Endpoint | Who | Request → response |
|---|---|---|
| `POST /sales-events` | POS key | `{"saleId": "S-000123", "completedAt": "2026-10-19T14:32:10+08:00", "items": [{"sku": "SKU-2040", "quantity": 1}]}` → `201 {"status": "applied", "saleId": "S-000123", "reorderTriggered": ["SKU-2040"]}`; a repeat → 200 with the same body |
| `PUT /items/{sku}` | POS key | `{"name": "Green Tea"}` → `201 {...item}` if created (quantity 0, default reorder settings), `200` if renamed or repeated |
| `GET /items` | SC, M | → `200 [{"sku": "SKU-2040", "name": "Instant Noodles", "quantity": 5, "available": 5, "reorderThreshold": 5, "reorderQuantity": 40, "supplierId": 2, "low": true, "negative": false}]` |
| `GET /items/{sku}` | SC, M | → `200 {...item, "movements": [{"change": -1, "reason": "SALE", "reference": "S-000001", "user": "pos", "createdAt": "..."}]}`; 404 if unknown |
| `PUT /items/{sku}/policy` | SC, M | `{"reorderThreshold": 5, "reorderQuantity": 40, "supplierId": 2}` → `200 {...item}` |
| `POST /items/{sku}/receipts` | SC, M | `{"quantity": 40, "poId": "PO-0001"}` (`poId` optional) → `201 {...item}`. Also notifies Supplier, which closes the PO. |
| `POST /items/{sku}/adjustments` | SC, M | `{"change": -2, "reason": "damaged"}` → `201 {...item}` |
| `POST /imports` | SC, M | Optional `Idempotency-Key`. `{"mode": "add", "fileName": "delivery.xlsx", "rows": [{"sku": "SKU-2040", "quantity": 40, "poId": "PO-0001"}, {"sku": "SKU-1001", "quantity": 24, "reorderThreshold": 10}]}` → `201 {"mode": "add", "rows": 2, "changed": 2, "results": [{"sku": "SKU-2040", "name": "Instant Noodles", "before": 5, "after": 45, "change": 40}, ...]}`. `mode: "set"` replaces quantities (stock count). A row may also carry `"supplierId"`, and `"create": true` with a `"name"` for a product just added in POS (its stock item is created if needed). Any bad row → 400 and nothing changes. |
| `GET /problems?status=OPEN` | SC, M | → `200 [{"id": 1, "sku": "SKU-2040", "type": "NEGATIVE_STOCK", "details": "Stock is -4 after sale S-000003", "status": "OPEN"}]` |
| `POST /problems/{id}/review` | SC, M | → `200 {...problem, "status": "REVIEWED"}` |

Also `GET /api/v1/pending-calls` and `POST /api/v1/pending-calls/{id}/retry` (SC, M), as in POS.

**Calls Inventory makes:** `POST {SUPPLIER_URL}/api/v1/supplier/reorder-triggers` with `Idempotency-Key: reorder-<sku>-<saleId>`, and `POST {SUPPLIER_URL}/api/v1/supplier/deliveries` with `Idempotency-Key: delivery-<movementId>`.

## Supplier (port 8003), under `/api/v1/supplier`

| Endpoint | Who | Request → response |
|---|---|---|
| `POST /reorder-triggers` | Inventory key | `{"sku": "SKU-2040", "name": "Instant Noodles", "currentStock": 5, "reorderThreshold": 5, "suggestedQuantity": 40, "triggeredBy": "S-000001", "supplierId": 2}` → `201 {"poId": "PO-0001", "status": "CREATED", "notification": "QUEUED"}`. If an open PO already exists → `200 {"poId": "PO-0001", "status": "SENT", "notification": "NONE"}`. Unknown supplier → 400. |
| `POST /deliveries` | Inventory key | `{"sku": "SKU-2040", "quantity": 40, "poId": "PO-0001"}` → `200 {"status": "received", "poId": "PO-0001"}`; no open PO → `200 {"status": "no open order"}`; PO not open or wrong SKU → 409 |
| `GET /purchase-orders?status=SENT` | M | → `200 [{"poId": "PO-0001", "sku": "SKU-2040", "itemName": "Instant Noodles", "quantity": 40, "supplierName": "Golden Grocers Wholesale", "status": "SENT", "allowedChanges": ["CONFIRMED", "CANCELLED"], ...}]` |
| `GET /purchase-orders/{poId}` | M | → `200 {...po, "emails": [{"to": "...", "subject": "Purchase Order PO-0001 – SKU-2040", "status": "SENT", ...}]}` |
| `PATCH /purchase-orders/{poId}` | M | `{"status": "CONFIRMED"}` → `200 {...po}`. Allowed: SENT→CONFIRMED, CONFIRMED→RECEIVED, CREATED/SENT/CONFIRMED→CANCELLED; anything else → 409 |
| `POST /purchase-orders/{poId}/resend` | M | → `200 {"emailId": 4, "status": "SENT"}`; 409 if there is no failed email |
| `GET /suppliers` | M, SC (read) | → `200 [{"id": 1, "name": "Metro Beverages", "email": "orders@metrobev.test", "leadTimeDays": 2, "active": true}]` |
| `POST /suppliers` | M | `{"name": "Fresh Farms", "email": "orders@freshfarms.test", "leadTimeDays": 3}` → `201 {...supplier}` |
| `PUT /suppliers/{id}` | M | `{"name": "...", "email": "...", "leadTimeDays": 3, "active": false}` → `200 {...supplier}` |

Also `GET /api/v1/emails?status=FAILED` and `POST /api/v1/emails/{id}/resend` (M).

## Equipment (port 8004)

| Endpoint | Who | Request → response |
|---|---|---|
| `POST /api/v1/equipment` | T, M | `{"id": "EQ-SCN-01", "name": "Counter scanner", "type": "BARCODE_SCANNER", "serialNo": "BS-3001", "location": "Counter 1", "installDate": "2025-02-01", "warrantyEnd": "2027-02-01", "expectedLifeMonths": 48}` → `201 {...device}`; 409 if the ID or serial already exists |
| `GET /api/v1/equipment/risk-summary` | T, M | → `200 [{...device, "risk": {"score": 70.0, "level": "HIGH", "factors": {...}, "recordedAt": "..."}, "activeAlert": {...} or null}]` |
| `GET /api/v1/equipment/settings` | M | → `200 {"thresholds": [{"metric": "cpuTempC", "category": "Hardware", "healthy": 65, "critical": 90}], "weights": {"Hardware": 0.3, ...}, "history": [...]}` |
| `PUT /api/v1/equipment/settings` | M | `{"thresholds": [{"metric": "cpuTempC", "healthy": 60, "critical": 88}], "weights": {"Hardware": 0.3, "Network": 0.2, "Peripherals": 0.2, "Stability": 0.2, "Age": 0.1}}` → `200 {...settings}`; 400 if the weights don't add to 1.0 or healthy ≥ critical |
| `GET /api/v1/equipment/{id}` | T, M | → `200 {...device, "agePct": 72.9, "risk": {...}, "scores": [last 20], "alerts": [...], "maintenance": [...]}` |
| `POST /api/v1/equipment/{id}/telemetry` | telemetry key | Header `Idempotency-Key: EQ-PRN-01-20261206T132000`; `{"recordedAt": "2026-12-06T13:20:00Z", "metrics": {"printerErrors24h": 9}}` → `202 {"status": "accepted", "readingId": "R-12"}`; a repeat → 200; unknown device → 404; unknown metric → 400 |
| `GET /api/v1/equipment/{id}/risk` | T, M | → `200 {"deviceId": "EQ-PRN-01", "score": 70.0, "level": "HIGH", "factors": {"values": {...}, "subScores": {...}, "categoryScores": {...}, "base": 41.2, "trend": 0, "criticalFloor": true, "top": [{"metric": "printerErrors24h", "value": 9, "subScore": 100, "action": "Check the printer head, paper path, and cable"}]}}` |
| `POST /api/v1/equipment/{id}/maintenance-logs` | T, M | `{"action": "Replaced print head"}` → `201 {"id": 1, "technician": "technician", "alertId": 1, "resolvedAlert": 1, ...}` |
| `GET /api/v1/alerts?status=OPEN` | T, M | → `200 [{"id": 1, "deviceId": "EQ-PRN-01", "score": 70.0, "status": "NOTIFIED", "lastEmailedAt": "...", ...}]` |
| `POST /api/v1/alerts/{id}/acknowledge` | T, M | → `200 {...alert, "status": "ACKNOWLEDGED"}`; 409 if already acknowledged or resolved |

Also `GET /api/v1/emails` and `POST /api/v1/emails/{id}/resend` (T, M).

Metrics a device may send: `cpuTempC`, `diskUsedPct`, `memoryUsedPct`, `latencyMs`, `packetLossPct`, `printerErrors24h`, `scannerFailRatePct`, `unplannedReboots7d`, `transactionErrorPct`. (`agePct` is calculated by the service.)
