# StockSync (Full Basic Version): Developer Build Prompt

> Paste everything below into an AI coding assistant (Claude Code, Cursor, Copilot, etc.) in an empty folder.

---

## 1. Your role and rules

You are a senior Python developer. Build **StockSync**, a complete, usable retail system for one small store, as described in the "StockSync TOGAF Project Proposal". It must include **every feature, role, and rule below**, but built in the **simplest way that works**: plain code, simple pages, few libraries, no clever abstractions.

Rules:
- Implement everything in this prompt. Do not add features that are not listed.
- Prefer the simplest working solution. Short, readable code beats flexible code.
- Work in the order in Section 12. Run the tests after each step and fix failures before moving on.
- Never put passwords or keys in the code. Read them from a `.env` file; commit only `.env.example`.
- If something is unclear, choose the simplest option and write it down in `docs/DECISIONS.md`.

## 2. What the system is

One **Portal** that people use, and four **back-end services** that do the work. Each has **its own database file** and never opens another one's database. They talk only through HTTP/JSON calls, and send email through SMTP.

| App | Port | Database | Owns |
|---|---|---|---|
| Portal | 8000 | `data/portal.db` | Users, login, every web page, the role-based menu |
| POS | 8001 | `data/pos.db` | Products, prices, cashier sales |
| Inventory | 8002 | `data/inventory.db` | Stock levels, stock history, reorder settings |
| Supplier | 8003 | `data/supplier.db` | Suppliers, purchase orders, supplier emails |
| Equipment | 8004 | `data/equipment.db` | Devices, readings, risk scores, alerts, maintenance |

- **The Portal** is the only thing staff open in a browser. It has one login, one dashboard, and a menu that shows only what the user's role may use. It holds no business data: every page gets its data by calling the services' APIs.
- **The four services are API only** (JSON, no web pages). They keep working on their own: checkout data is saved by POS even when Inventory is down, and everything catches up when it is back.

Automatic chains:
1. **Sell-to-Replenish:** cashier completes a sale → POS sends it to Inventory → Inventory lowers stock exactly once → if stock ≤ reorder threshold, Inventory sends a reorder to Supplier → Supplier creates a purchase order (PO) → Supplier emails the supplier → goods are received in Inventory → the PO is closed.
2. **Monitor-to-Maintain:** devices (or the simulator) send readings to Equipment → Equipment calculates a risk score → if High, Equipment creates an alert and emails the maintenance contact → technician acknowledges → technician records maintenance → the alert closes and the device's history is reset.

Out of scope: card payments, multiple stores, machine learning, accounting/tax, customer accounts, e-commerce, a message broker. Store no customer personal data.

## 3. Technology (fixed, keep it basic)

| Need | Use |
|---|---|
| Language | Python 3.12 |
| Web framework | FastAPI + Uvicorn (use `lifespan`, not `on_event`) |
| Database | SQLite, one file per app, through SQLModel. Create tables on startup. |
| Excel files | `openpyxl` (read `.xlsx` for the stock import) |
| Pages (Portal only) | Jinja2 templates, plain HTML forms, one CSS file (Pico.css, saved locally). No JavaScript framework. **Light theme always** (`data-theme="light"`, never follows the computer's dark mode), soft colours, and every status shown as a coloured dot **plus a word**, never colour alone. Auto-refresh with `<meta http-equiv="refresh">`, or a few lines of plain script that skip the refresh while someone is typing. |
| App-to-app calls | `httpx` (timeout 5 seconds, 1 second to connect, so a stopped service fails fast). All calls go through one function in `common/http.py`, so tests can route them in-process. |
| Times | Timezone-aware UTC everywhere (`datetime.now(timezone.utc)`); pages say "UTC" |
| Passwords | The `bcrypt` package used directly (`bcrypt.hashpw` / `bcrypt.checkpw`). Do not use `passlib`; it breaks with current `bcrypt` releases. |
| Email | Python's built-in `smtplib`. If `SMTP_HOST` is empty, print emails to the console instead (for development). |
| Background jobs | One simple loop per service, started at app startup, that runs every 10 seconds |
| Tests | `pytest` + FastAPI `TestClient` |
| Running | `docker compose up` (one container per app, each with its own data volume). Also provide `python run_all.py` to run all five without Docker. |

**Settings in `.env.example`** (every key the code reads must be listed here, with a safe example value):

| Key | Used by | Example |
|---|---|---|
| `SESSION_SECRET` | Portal | `change-me-long-random-string` |
| `INVENTORY_URL`, `SUPPLIER_URL`, `EQUIPMENT_URL`, `POS_URL` | callers | `http://127.0.0.1:8002` … (use `127.0.0.1`, not `localhost`: on Windows `localhost` tries IPv6 first and adds about 2 seconds to every call). With Docker, `docker-compose.yml` overrides them with service names, e.g. `http://inventory:8002`, because `localhost` inside a container is the container itself. |
| `PORTAL_API_KEY` | key the Portal uses to call all four services | `change-me` |
| `INVENTORY_API_KEY` | key POS uses to call Inventory | `change-me` |
| `SUPPLIER_API_KEY` | key Inventory uses to call Supplier | `change-me` |
| `EQUIPMENT_API_KEY` | key the telemetry agent uses | `change-me` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SMTP_FROM` | Supplier, Equipment | empty host = print emails to the console |
| `STORE_NAME`, `STORE_CONTACT_EMAIL` | Supplier emails | `Corner Mart`, `owner@cornermart.test` |
| `MAINTENANCE_EMAIL` | Equipment alerts | `tech@cornermart.test` |
| `MANAGER_EMAIL` | Equipment 24-hour escalation | `manager@cornermart.test` |
| `DEFAULT_REORDER_THRESHOLD`, `DEFAULT_REORDER_QUANTITY` | Inventory, for products added in POS | `5`, `20` |
| `SEED_MANAGER_PASSWORD`, `SEED_CASHIER_PASSWORD`, `SEED_CLERK_PASSWORD`, `SEED_TECHNICIAN_PASSWORD` | `seed.py` | `change-me` |
| `PORTAL_DB`, `POS_DB`, `INVENTORY_DB`, `SUPPLIER_DB`, `EQUIPMENT_DB` | each app | `data/portal.db` … |

## 4. Folder layout

```
stocksync/
├── docker-compose.yml
├── Dockerfile                 # one image; the app to run is chosen by the APP env variable
├── run_all.py                 # starts the 5 apps without Docker (--only / --skip options)
├── requirements.txt
├── .env.example
├── README.md
├── portal/       app.py, models.py, templates/, static/pico.min.css
├── pos/          app.py, models.py
├── inventory/    app.py, models.py
├── supplier/     app.py, models.py
├── equipment/    app.py, models.py, risk.py
├── common/       config.py, db.py, security.py, middleware.py, outbox.py, mailer.py, http.py   # generic helpers only, no business rules
├── telemetry/    agent.py   # sends readings; --simulate mode for demos
├── seed.py
├── tests/
└── docs/         ARCHITECTURE.md, DECISIONS.md, USER_GUIDE.md, API.md
```

## 5. Portal: login, dashboard, and roles

**Login.** The Portal has the only `User` table (`id, username, full_name, password_hash, role, active`). Use a signed session cookie (`SessionMiddleware`, secret from `.env`). On a failed login, show "Wrong username or password". Deactivated users cannot log in. If someone opens a page without being logged in, redirect them to `/login` (HTTP 303), then back to the page they wanted. Each person has **one account for the whole system**.

**Roles.** Four roles. The Manager (the store owner) is above everyone and also does the purchasing; the other three roles are peers, each with its own area.

**Few pages: related things share a page.** Each area is one page with sections, and detail pages open from it.

**Layout:** a **sidebar** on the left (not a top bar): the StockSync name, the menu with an icon per entry, an "On this page" list linking to the current page's sections, and the user's name and role with Log out at the bottom. On narrow screens it sits above the content. Every area page starts with a row of **headline tiles** (the key numbers for that area).

| Role | Menu | Their Dashboard shows | Can do |
|---|---|---|---|
| Cashier | Dashboard | **Checkout** (cart, product list), then **my recent sales** | Make sales, see own sales and receipts |
| Stock Clerk | Dashboard | **Stock problems**, **stock levels**, and any failed calls to Supplier | View stock, record deliveries, adjust stock, change reorder settings and the item's supplier, review stock problems |
| Technician | Dashboard | **Device risk cards**, **alerts**, register-a-device form, alert emails, and any failed alert emails | View risk dashboard, acknowledge alerts, record maintenance, register devices |
| Manager | Dashboard, Sales, Stock, Purchasing, Equipment, Admin | An **overview**: one tile per area with its key numbers and the health of the four services; a **sales-per-day bar chart for the last 7 days** (today highlighted, hover for details, table view); **today's top sellers**; the **5 items closest to their reorder point**; an **equipment risk** list; **open purchase orders**; **recent sales**; and a "Needs attention" list | Everything above, plus purchasing (POs, supplier emails, suppliers), products and prices, users, and risk settings |

The Manager's pages: **Sales** = the Cashier's dashboard plus all cashiers' sales, products and prices, and failed POS calls. **Stock** = the Stock Clerk's dashboard. **Purchasing** = purchase orders (status filter), suppliers (add/edit inline), failed supplier emails. **Equipment** = the Technician's dashboard plus a link to Risk settings. **Admin** = users (add, reset password, deactivate) and system status (each service's health and its waiting/sent/failed calls or emails).

Detail pages: receipt, stock item, purchase order, device, risk settings (Manager).

- The menu is built from one list of `(label, url, allowed roles)`; a user sees only their own entries.
- Opening a page that is not for your role gives a "Not allowed" page (403), even if you type the URL.
- Failed calls and failed emails show at the top of the page for their area ("Needs attention"), each with a Retry or Resend button.
- On the Manager's overview, a tile whose service is down says "Unavailable" and the rest of the page still works.
- If a service a page needs is down, show a friendly "<Service> is unavailable, try again shortly" page (503).

**How the services know who is acting.** The Portal calls the services with `X-API-Key: <PORTAL_API_KEY>`, plus `X-User: <username>` and `X-Role: <role>`. Each service **still checks the role itself** on every endpoint (403 if not allowed), so the rules hold even if a page is wrong.

## 6. Things every service has

**Service keys.** Every API call needs `X-API-Key`. Each service accepts only its own keys:

| Service | Accepted keys |
|---|---|
| POS | `PORTAL_API_KEY` |
| Inventory | `PORTAL_API_KEY`, `INVENTORY_API_KEY` (from POS) |
| Supplier | `PORTAL_API_KEY`, `SUPPLIER_API_KEY` (from Inventory) |
| Equipment | `PORTAL_API_KEY`, `EQUIPMENT_API_KEY` (from the telemetry agent) |

No key, a wrong key, or the Portal key without `X-User`/`X-Role` → 401. A key that is valid but not allowed on that endpoint, or a role that is not allowed → 403.

**Request ID.** A small middleware reads `X-Correlation-ID` or creates one, adds it to every log line, and passes it on to the next app, so one sale can be followed through Portal, POS, Inventory, and Supplier logs. Log one line per change: time, correlation ID, user or service, what changed.

**Health.** `GET /health` (no key needed) returns `{"status": "ok", "service": "<name>"}`, or 503 if the database can't be opened. The Portal has one too.

**Safe repeats (idempotency).** Each service that receives calls from another service has a `ProcessedRequest(key PK, response JSON, created_at)` table. The caller sends an `Idempotency-Key` header. If the key was seen before, return the saved response with 200 and change nothing. Save the key in the same database transaction as the change.

**Sending later when another service is down (simple outbox).** A service that needs to call another one first saves the call in its own `PendingCall(id, method, url, body JSON, idempotency_key, correlation_id, attempts, last_error, status, created_at)` table, in the same transaction as its own change. `correlation_id` is the request ID of the action that created the call; every send and retry passes it in `X-Correlation-ID`. It then tries to send right away. The background loop retries every 10 seconds anything still `PENDING`. On success, mark it `SENT`. On a 400/401/403/404/409/422 answer (a problem a retry won't fix), mark it `FAILED`; it shows at the top of that area's Portal page with a Retry button. Never delete pending calls, so nothing is lost if a service restarts. Each service with an outbox has `GET /api/v1/pending-calls?status=` and `POST /api/v1/pending-calls/{id}/retry`.

**Errors.** Return JSON `{"error": "<message>"}` with these codes: 200 ok or repeat, 201 created, 202 accepted, 400 bad input, 401 no valid key, 403 not allowed, 404 not found, 409 conflict, 503 temporarily unavailable.

**Emails.** Every email sent is also saved in that service's `EmailLog(id, to, subject, body, status, attempts, last_error, created_at, sent_at, po_id, alert_id)` with status QUEUED, SENT, or FAILED. Sending is tried right away; failures are retried by the background loop, and after 5 failed tries the email is marked FAILED and shown at the top of that area's Portal page with a Resend button. Each service that sends email has `GET /api/v1/emails?status=` and `POST /api/v1/emails/{id}/resend`.

## 7. POS service

Tables: `Product(sku PK, name, price, active, updated_at)`, `Sale(id, cashier, completed_at, total, synced)`, `SaleItem(id, sale_id, sku, name, quantity, price)`, plus `PendingCall`.

API (roles in brackets; "Portal" means the call comes from the Portal with that user's role):
- `GET /api/v1/products` [Cashier, Manager]: active products and prices (`?all=true` includes inactive, Manager only).
- `POST /api/v1/products` [Manager] with `{"sku", "name", "price"}` → 201; 409 if the SKU exists. `PUT /api/v1/products/{sku}` [Manager] with `{"name", "price", "active"}`.
- `POST /api/v1/sales` [Cashier, Manager] with `{"items": [{"sku": "SKU-1001", "quantity": 2}]}` → 201 with the sale and its items. Unknown or inactive SKU, or quantity under 1 → 400. Price is taken from the product table. The cashier is the `X-User`. In one transaction, save the sale, its items, and a `PendingCall` to Inventory. Respond without waiting for Inventory. **Checkout must work even when Inventory is down.**
- `GET /api/v1/sales?synced=false` and `GET /api/v1/sales/{id}` [Cashier sees own, Manager sees all].
- `GET /api/v1/sales/summary?days=7` [Cashier (own), Manager]: sales count and total per day (UTC), today's count, total and items sold, today's top 5 sellers, and how many sales are still waiting for Inventory. Declare it before `/sales/{id}`.

The call to Inventory: `POST /api/v1/inventory/sales-events`, header `Idempotency-Key: sale-S-<id>`, body:
```json
{ "saleId": "S-000123", "completedAt": "2026-10-19T14:32:10+08:00",
  "items": [ { "sku": "SKU-1001", "quantity": 2 }, { "sku": "SKU-2040", "quantity": 1 } ] }
```
When it succeeds, set `Sale.synced = true`.

**Product sync to Inventory.** When a Manager adds a product or changes its name, save a `PendingCall` in the same transaction: `PUT /api/v1/inventory/items/{sku}` with `Idempotency-Key: product-<sku>-<updated_at>` and body `{"name": "..."}`. Prices stay in POS only.

Portal (Cashier's dashboard, Manager's **Sales** page):
- **Checkout:** a box to type or scan a SKU (Enter adds it), a product list to click, the cart (kept in the Portal session) with quantities and remove buttons, the total, and "Complete sale". Afterwards show a printable receipt (sale number, items, total, time, cashier).
- **Recent sales:** list with Synced / Waiting badge and a "Waiting for Inventory" filter. Cashier sees own, Manager sees all.
- **Products and prices (Manager only):** add and edit products and prices, in a collapsible section.

## 8. Inventory service

Tables: `StockItem(sku PK, name, quantity, reorder_threshold, reorder_quantity, supplier_id)`, `StockMovement(id, sku, change, reason, reference, created_at, user)` where reason is SALE, DELIVERY, or ADJUSTMENT, `StockProblem(id, sku, type, details, status, created_at)` where type is NEGATIVE_STOCK, UNKNOWN_SKU, or NO_SUPPLIER and status is OPEN or REVIEWED, plus `ProcessedRequest`, `PendingCall`.

API (all under `/api/v1/inventory`):
- `POST /sales-events` [POS key] → 201 `{"status": "applied", "saleId": "...", "reorderTriggered": ["SKU-2040"]}`; 200 with the saved answer on a repeat. In one transaction:
  1. For each item, lower `quantity` and add a SALE movement with the sale ID as reference.
  2. Unknown SKU: don't fail the sale; record an UNKNOWN_SKU problem.
  3. If quantity goes below 0, keep it, show "available" as 0, and record a NEGATIVE_STOCK problem.
  4. If the new quantity ≤ `reorder_threshold`, add a `PendingCall` to Supplier `POST /api/v1/supplier/reorder-triggers` with `Idempotency-Key: reorder-<sku>-<saleId>` and body `{"sku", "name", "currentStock", "reorderThreshold", "suggestedQuantity": reorder_quantity, "triggeredBy": saleId, "supplierId"}`. If the item has no supplier, don't call Supplier; record a NO_SUPPLIER problem instead, **unless an OPEN NO_SUPPLIER problem already exists for that item** (one per item until reviewed).
- `PUT /items/{sku}` [POS key] with `{"name"}`: create the item with quantity 0 and the default reorder settings (`DEFAULT_REORDER_THRESHOLD` / `DEFAULT_REORDER_QUANTITY`, no supplier) if it doesn't exist, otherwise update only the name. 201 created, 200 updated or repeated. **Items are created only this way** (and by `seed.py`), so every item is also a POS product.
- `GET /items` and `GET /items/{sku}` (with movement history) [Stock Clerk, Manager]: 404 if unknown.
- `PUT /items/{sku}/policy` [Stock Clerk, Manager] with `{"reorderThreshold": 5, "reorderQuantity": 40, "supplierId": 1}`. The Portal shows the supplier as a drop-down filled from Supplier's `GET /suppliers`.
- `POST /items/{sku}/receipts` [Stock Clerk, Manager] with `{"quantity": 40, "poId": "PO-0057"}` (`poId` optional): in one transaction, add the quantity, add a DELIVERY movement (reference = `poId` or "delivery"), and save a `PendingCall` to Supplier `POST /api/v1/supplier/deliveries` with `Idempotency-Key: delivery-<movementId>` and body `{"sku", "quantity", "poId"}`.
- `POST /items/{sku}/adjustments` [Stock Clerk, Manager] with `{"change": -2, "reason": "damaged"}`.
- `POST /imports` [Stock Clerk, Manager] with `{"mode": "add" | "set", "fileName", "rows": [{"sku", "quantity", "reorderThreshold"?, "reorderQuantity"?, "poId"?, "supplierId"?, "create"?, "name"?}]}` (at most 2000 rows; optional `Idempotency-Key`). **All or nothing:** any unknown SKU, duplicate SKU, or bad number → 400 and nothing changes. `add` = goods received: like a receipt per row (DELIVERY movement + delivery call to Supplier). `set` = stock count: the quantity replaces the record (ADJUSTMENT movement for the difference, reference `stock count (import <file>)`). Optional reorder and supplier columns update the item. A row with `"create": true` and a `name` is a new product the Portal has just added in POS: its stock item is created (quantity 0, default reorder settings) if POS's product sync hasn't created it yet, then the quantity is applied. → 201 with the before/after quantity of each row and how many items were created.
- `GET /problems?status=` and `POST /problems/{id}/review` [Stock Clerk, Manager].
- Pending calls [Stock Clerk, Manager].

Portal (Stock Clerk's dashboard, Manager's **Stock** page): **stock problems** first (Open / All, with a "Mark reviewed" button), then the **stock levels** table, low items first, with a bar showing stock against the reorder point and a **Low** badge when quantity ≤ threshold and a **Negative** badge below 0; an **Import stock from a file** button at the top that opens a separate **Import** page (`/stock/import`, below) rather than a section on the Stock page; item page with movement history and forms for delivery (with optional PO number), adjustment, and reorder settings with supplier.

## 9. Supplier service

Tables: `Supplier(id, name, email, lead_time_days, active)`, `PurchaseOrder(id, sku, item_name, quantity, supplier_id, status, triggered_by, created_at, updated_at)` where status is CREATED, SENT, CONFIRMED, RECEIVED, or CANCELLED, plus `ProcessedRequest`, `EmailLog`.

API (all under `/api/v1/supplier`):
- `POST /reorder-triggers` [Inventory key]:
  - If the SKU already has an **open** PO (CREATED, SENT, or CONFIRMED), return 200 with that PO and create nothing. Only one open PO per item.
  - Unknown or inactive supplier → 400.
  - Otherwise create a PO with `quantity = suggestedQuantity` and queue an email to the supplier. Return 201 `{"poId": "PO-0057", "status": "CREATED", "notification": "QUEUED"}`.
- `POST /deliveries` [Inventory key] with `{"sku", "quantity", "poId"}`: mark the PO RECEIVED. If `poId` is given it must exist (404), match the SKU, and be open (otherwise 409). Without `poId`, use the SKU's open PO; if there is none, return 200 `{"status": "no open order"}` and change nothing.
- `GET /purchase-orders?status=` and `GET /purchase-orders/{id}` (with its emails) [Manager].
- `PATCH /purchase-orders/{id}` [Manager] with `{"status": "CONFIRMED"}`. Allowed: SENT→CONFIRMED, CONFIRMED→RECEIVED, and CREATED/SENT/CONFIRMED→CANCELLED. Anything else → 409.
- `GET /suppliers` [Manager, Stock Clerk (read only)]; `POST /suppliers`, `PUT /suppliers/{id}` [Manager].
- Emails [Manager].

When the PO email is sent, set the PO to SENT (if it is still CREATED). If sending fails, the PO stays CREATED and the email shows FAILED after 5 tries. Email subject: `Purchase Order PO-0057 – SKU-2040`. Body: store name, PO number, date, SKU, item name, quantity, requested delivery date (today + lead time), and the store's contact email.

**Stock import (Portal).** Upload a `.xlsx` or `.csv` file (up to 2 MB, 2000 rows) and choose what the quantities mean: **Goods received** (add) or **Stock count** (set). The first row names the columns, matched loosely ("SKU"/"Item code", "Quantity"/"Qty"/"Count", "Name", "Price", "Reorder at", "Reorder qty", "Supplier" (name or number), "PO number"); SKU and Quantity are required, other columns are ignored. **New products (Manager only):** a SKU that doesn't exist yet is added when its row has a Name and a Price. On confirm, the Portal first creates it in POS (`POST /api/v1/products`; "already exists" is fine), then sends the row to `POST /imports` with `"create": true`. For the Stock Clerk, a new SKU is skipped with "only the Manager can add new products". Existing products are never renamed or repriced by an import. The Portal reads the file (`openpyxl` for Excel, the `csv` module for CSV, with `,` `;` or tab) in `portal/importer.py`, then shows a **preview**: every row with its current quantity, the quantity after import, the change, and OK, **New product**, or the reason it will be skipped (new SKU without a Name and Price, unknown supplier, duplicate, not a whole number...). Nothing changes until the user clicks **Import N rows**, which sends only the OK rows to `POST /imports` with a one-time `Idempotency-Key`, so a double-click imports once. A **template** (`GET /stock/import/template.csv`) lists every item with its current quantity, reorder settings, and supplier (and price, for the Manager). Old `.xls` files are refused with "Save As .xlsx or .csv".

Portal (Manager's **Purchasing** page): PO list with status filter and the supplier list with add/edit, on one page; PO page with email history, buttons for the allowed status changes, and Resend when failed.

## 10. Equipment service

Tables:
- `Device(id PK e.g. "EQ-POS-02", name, type, serial_no unique, location, install_date, warranty_end, expected_life_months, status, baseline_at)`. Type is POS_TERMINAL, RECEIPT_PRINTER, BARCODE_SCANNER, or NETWORK_DEVICE.
- `Reading(id, device_id, recorded_at, metrics JSON, idempotency_key unique)`
- `RiskScore(id, device_id, reading_id, score, level, factors JSON, created_at)`
- `Alert(id, device_id, score, status, created_at, last_emailed_at, last_emailed_score, acknowledged_by, acknowledged_at, resolved_at)`. Status is OPEN, NOTIFIED, ACKNOWLEDGED, or RESOLVED.
- `MaintenanceLog(id, device_id, action, technician, performed_at, alert_id)`
- `Threshold(metric PK, category, healthy, critical)` and `CategoryWeight(category PK, weight)`, created with the defaults below on first start, editable by the Manager
- `SettingsChange(id, what, old_value, new_value, changed_by, changed_at)`: history of every settings change
- plus `ProcessedRequest`, `EmailLog`

API (Technician and Manager unless noted):
- `POST /api/v1/equipment`: register a device (409 if the ID or serial number already exists).
- `GET /api/v1/equipment/risk-summary`: every device with its latest level. (Declare fixed paths like this one before the `/{id}` paths.)
- `GET/PUT /api/v1/equipment/settings` [Manager]: thresholds, weights, and change history (weights must add up to 1.0, healthy must be below critical).
- `GET /api/v1/equipment/{id}`: details, latest factors, last 20 scores, alert history, maintenance history.
- `POST /api/v1/equipment/{id}/telemetry` [telemetry key] with `Idempotency-Key: <deviceId>-<YYYYMMDDTHHMMSS>` and body `{"recordedAt": "...", "metrics": {"cpuTempC": 82, ...}}` → 202 `{"status": "accepted", "readingId": "R-88213"}`; 200 on a repeat; 404 unknown device; 400 bad or unknown metric. Save the reading, then score it straight away.
- `GET /api/v1/equipment/{id}/risk`: latest score, level, and factors.
- `POST /api/v1/equipment/{id}/maintenance-logs` with `{"action": "..."}`: record maintenance.
- `GET /api/v1/alerts?status=` and `POST /api/v1/alerts/{id}/acknowledge`: 409 if already acknowledged or resolved.
- Emails.

**Risk score** (in `risk.py`, plain functions with no database code). Default thresholds and weights:

| Category (weight) | Metric | Healthy ≤ | Critical ≥ |
|---|---|---|---|
| Hardware (0.30) | `cpuTempC` | 65 | 90 |
| | `diskUsedPct` | 70 | 95 |
| | `memoryUsedPct` | 75 | 95 |
| Network (0.20) | `latencyMs` | 50 | 400 |
| | `packetLossPct` | 0.5 | 5 |
| Peripherals (0.20) | `printerErrors24h` | 0 | 8 |
| | `scannerFailRatePct` | 2 | 15 |
| Stability (0.20) | `unplannedReboots7d` | 0 | 5 |
| | `transactionErrorPct` | 0.5 | 3 |
| Age (0.10) | `agePct` = months since install ÷ expected life × 100 (calculated, never sent) | 60 | 100 |

1. **Sub-score** per metric: 0 at or below healthy, 100 at or above critical, a straight line in between.
2. **Category score** = average of its sub-scores. A metric missing from this reading uses the device's last value since `baseline_at`. A category with no data at all is left out, and the other weights are scaled up to add to 1.
3. **Base** = sum of weight × category score.
4. **Trend bonus:** using the device's last 6 scores since `baseline_at` (including this one), a category is "rising" if its average over the newest 3 is at least 5 points above its average over the 3 before. Add **+5 points per rising category, capped at 15 in total**. Fewer than 6 scores → 0.
5. **Score** = min(100, base + trend), rounded to 1 decimal. If any metric's sub-score is 100, the score is at least 70.
6. **Level:** under 40 LOW (normal); 40–69.9 MEDIUM (show "Inspection recommended"); 70+ HIGH (alert).
7. Save in `factors`: the values used, the sub-scores, category scores, trend, and the top 3 contributing metrics.
8. Score readings in order of `recordedAt`, not arrival time. A late reading that is older than the latest scored one is saved but not scored, and does not raise an alert.

**Worked example (must be a test):** category scores Hardware 72, Network 40, Peripherals 85, Stability 60, Age 50 → 21.6 + 8 + 17 + 12 + 5 = 63.6; with trend +10 → **73.6, HIGH**.

**Alerts:**
- HIGH and the device has no active alert (OPEN, NOTIFIED, or ACKNOWLEDGED) → create one and email `MAINTENANCE_EMAIL`. After it sends, set NOTIFIED.
- Only one active alert per device. Repeat emails happen only while the alert is OPEN or NOTIFIED; **once a technician ACKNOWLEDGES it, no more repeats are sent** until it is resolved.
  - **Score rise** (checked when a new reading is scored): if the new score is 10+ points above `last_emailed_score`, email `MAINTENANCE_EMAIL` again.
  - **24-hour escalation** (checked by the **background loop**, so it fires even if the device stops sending): if `last_emailed_at` — or `created_at` if no email has gone out yet — is more than 24 hours ago, email both `MAINTENANCE_EMAIL` and `MANAGER_EMAIL`, and set `last_emailed_at` to now.
- Email contents: device name, ID, location, score, level, top 3 factors with values, and a suggested action for the top factor (e.g. CPU temperature: "Check ventilation and fans"; disk: "Free up or replace the disk"; printer errors: "Check the printer head, paper path, and cable").
- **Recording maintenance** saves the log, sets `baseline_at` to now (so trend and old values start fresh), and marks the active alert RESOLVED.

Portal (Technician's dashboard, Manager's **Equipment** page), refreshing every 10 seconds: one **risk card** per device, highest risk first (coloured top edge, the level written out, score with a 0-100 bar marked at 40 and 70, last reading time, top factor, Acknowledge button); the **alerts** list with Acknowledge; a collapsible register-device form; collapsible alert-email history. Device page: details, a **score-trend chart** of the last 20 readings (with a table view), the factors driving the score with suggested actions, alert history, maintenance history, and a "Record maintenance" form. **Risk settings** page (Manager) for thresholds and weights with change history.

## 11. Telemetry agent (`telemetry/agent.py`)

One script with two modes, using `EQUIPMENT_API_KEY`:
- `--simulate` (for demos and testing): every 10 seconds sends readings for the seeded devices: `EQ-POS-01` healthy (LOW), `EQ-POS-02` slowly getting worse over about 30 readings (LOW → MEDIUM → HIGH), `EQ-PRN-01` failing (printer errors 9 or more, HIGH). Only send metrics that fit each device type. `--once` sends one round and exits.
- `--device EQ-POS-01` (real device): reads CPU temperature (if available), disk %, and memory % with `psutil`, and measures latency by timing a request to the Equipment `/health`.

If Equipment is down, keep unsent readings in a local JSON file and send them, oldest first, once it is back. Each reading has its idempotency key, so resending is safe.

## 12. Build order

1. **Foundation:** folders, `requirements.txt`, `.env.example`, `Dockerfile`, `docker-compose.yml`, `run_all.py`, the `common/` helpers (key check, role check, correlation ID, outbox, mailer), `/health` on all five apps, and the Portal's login, menu, and dashboard. Write `docs/API.md` listing every endpoint with an example request and response.
2. **POS + Inventory:** products, product sync, checkout, sales, the pending-call sender, sales-events with the repeat check, stock pages. Check: a sale lowers stock once, even if it is sent twice.
3. **Supplier:** reorder triggers, one open PO per item, deliveries, emails with retry, PO pages. Check: selling noodles down to the threshold creates one PO and one email.
4. **Equipment:** devices, telemetry, `risk.py`, alerts, maintenance, settings, dashboard, agent. Check: the failing printer raises one alert and email; maintenance resolves it.
5. **Seed data, Admin page (users and system status), and tests.**
6. **Docs:** `README.md` (setup, logins, URLs, demo steps), `docs/USER_GUIDE.md` (one short section per role), and `docs/ARCHITECTURE.md` (one short section per TOGAF phase, plus one simple diagram of the Portal, the four services, and their databases).

## 13. Seed data (`seed.py`, safe to run more than once)

`seed.py` is a one-time setup script, so it writes directly into each database; it is the only code allowed to do that (say so in the README).
- 10 products with the same SKUs in POS and Inventory (e.g. `SKU-1001` Bottled Water 0.80, `SKU-2040` Instant Noodles 1.20). `SKU-2040` starts at quantity 6, threshold 5, reorder quantity 40.
- 2 suppliers with every SKU assigned to one of them.
- 3 devices: `EQ-POS-01`, `EQ-POS-02`, `EQ-PRN-01` (one out of warranty).
- 4 Portal users, one per role (`manager`, `cashier`, `clerk`, `technician`), with passwords from `.env`.

## 14. Tests (`pytest`, keep them short)

Tests run all five apps in one process with `TestClient`; calls between apps are routed to the right `TestClient` instead of the network.

1. Risk: the worked example gives 73.6 HIGH.
2. Risk: sub-score is 0 at healthy, 100 at critical, 50 halfway.
3. Risk: one critical metric makes the score at least 70; levels split at 40 and 70.
4. Risk: trend gives 0 with fewer than 6 scores, +10 when two categories rise, and 15 (the cap) when four rise.
5. Inventory: the same sale sent twice lowers stock once.
6. Inventory: stock at the threshold creates a reorder call; above it does not.
7. Inventory: selling more than in stock records a NEGATIVE_STOCK problem.
8. Supplier: two triggers for the same SKU give one open PO and one email.
9. Supplier: an invalid status change returns 409.
10. Supplier: a failing SMTP server leaves the PO CREATED and the email FAILED after 5 tries.
11. Equipment: a HIGH reading creates one alert and one email; a second does not; after 24 hours (fake the clock) the background check emails the technician and manager, but not once the alert is acknowledged; maintenance resolves it.
12. Equipment: the same reading sent twice is stored once.
13. POS: a sale still succeeds when Inventory is unreachable, and is sent once it is back.
14. Security: an API call without a key gets 401; the Portal key without `X-User` gets 401; a wrong role gets 403 from the service; a logged-out page visit redirects to `/login`.
15. Every app's `/health` returns 200.
16. Inventory + Supplier: recording a delivery for an item with an open PO marks that PO RECEIVED, and a later low-stock sale can create a new PO.
17. POS + Inventory: adding a product in POS creates it in Inventory with quantity 0 and the default reorder settings; renaming it updates the name only.
18. Retries keep the request ID: a pending call retried after a failure sends the same `X-Correlation-ID` it was created with.
19. Portal: the Cashier, Stock Clerk, and Technician each see only Dashboard in the menu, with their whole area on it; the Manager sees Dashboard, Sales, Stock, Purchasing, Equipment, Admin; opening another role's page gives 403.

## 15. Done when

- `docker compose up` (or `python run_all.py`) starts all five apps.
- Every feature above works through the Portal, for every role.
- All 19 tests pass.
- Stopping any one service does not lose or corrupt data in the others, and everything catches up when it restarts.
- No app reads another app's database (except `seed.py`), and no secrets are in the code.
- `README.md` shows how to install, run, log in, and demo the two chains.

Start with step 1 of Section 12. First list the files you will create, then build them.
