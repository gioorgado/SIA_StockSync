# StockSync architecture

Organised by the phases of the TOGAF Architecture Development Method (ADM), following the StockSync TOGAF Project Proposal.

## Diagram

```
                 Staff (browser)
                       │  one login, role-based menu
                       ▼
              ┌──────────────────┐
              │  Portal  :8000   │── portal.db (users only)
              └────────┬─────────┘
       X-API-Key + X-User + X-Role (HTTP/JSON)
     ┌──────────────┬──┴───────────┬──────────────┐
     ▼              ▼              ▼              ▼
┌─────────┐   ┌───────────┐   ┌──────────┐   ┌───────────┐
│ POS     │──▶│ Inventory │──▶│ Supplier │   │ Equipment │◀── telemetry agent
│ :8001   │   │ :8002     │   │ :8003    │   │ :8004     │    (devices / simulator)
└────┬────┘   └─────┬─────┘   └────┬─────┘   └─────┬─────┘
  pos.db     inventory.db     supplier.db    equipment.db
                                   │               │
                                   ▼               ▼
                             SMTP: supplier   SMTP: technician
                             order emails     and manager alerts
```

Arrows between services are calls sent through each caller's outbox (`PendingCall`). They are retried until delivered, carry an `Idempotency-Key` so a repeat changes nothing, and keep the original `X-Correlation-ID`.

## Preliminary phase

- Scope: one small store, one architecture team. Principles: **keep it simple**; **each service owns its data**; **no lost sales**; **no secrets in code**.
- Out of scope: card payments, multiple stores, machine learning, accounting, customer accounts, e-commerce, a message broker. No customer personal data is stored.

## Phase A: Architecture vision

- Problem: stock runs out without anyone noticing, reorders are manual, and broken tills or printers are found only when they fail.
- Vision: sales update stock automatically, low stock reorders itself, and equipment warns before it fails, all from one simple Portal.
- Stakeholders: Manager (owner, also does the purchasing), Cashier, Stock Clerk, Technician, suppliers.

## Phase B: Business architecture

- Two value streams: **Sell-to-Replenish** (sale → stock → reorder → PO email → delivery) and **Monitor-to-Maintain** (reading → risk score → alert → acknowledge → maintenance).
- Roles map onto Portal menu sections. The Manager (owner) is above the three peer roles and also does the purchasing (see `USER_GUIDE.md`).
- Business rules: stock lowers exactly once per sale; one open PO per item; one active alert per device; repeat alert emails stop when an alert is acknowledged; escalation to the Manager after 24 hours.

## Phase C: Information systems architecture

**Data.** Each app owns one SQLite file, and no app opens another's.

| Store | Main entities |
|---|---|
| portal.db | User |
| pos.db | Product, Sale, SaleItem, PendingCall |
| inventory.db | StockItem, StockMovement, StockProblem, ProcessedRequest, PendingCall |
| supplier.db | Supplier, PurchaseOrder, EmailLog, ProcessedRequest |
| equipment.db | Device, Reading, RiskScore, Alert, MaintenanceLog, Threshold, CategoryWeight, SettingsChange, EmailLog |

Products are owned by POS and copied into Inventory by the product sync, so names match. Prices stay in POS.

**Applications.** The Portal is presentation only. POS, Inventory, Supplier, and Equipment are API-only services (see `API.md`). The risk formula is a set of pure functions in `equipment/risk.py`. Shared, rule-free helpers live in `common/`: key and role checks, request ID, outbox, idempotency, email log, and mailer.

## Phase D: Technology architecture

Python 3.12, FastAPI + Uvicorn, SQLModel on SQLite, Jinja2 + Pico.css (no JavaScript framework), httpx for app-to-app calls, `smtplib` for email, and bcrypt for passwords. It runs as five containers with five volumes (`docker compose`), or as five local processes (`run_all.py`). One background loop per service runs every 10 seconds, retrying calls and emails and checking for 24-hour escalations.

## Phase E: Opportunities and solutions

Basic, reliable building blocks were chosen over infrastructure:
- An **outbox table** instead of a message broker: a call is saved in the same transaction as the change, then sent and retried.
- **Idempotency keys** instead of distributed transactions: a repeated call returns the saved answer.
- **Console email** in development, and SMTP in production, through the same code path.

## Phase F: Migration planning

1. Foundation and Portal login → 2. POS + Inventory → 3. Supplier → 4. Equipment + telemetry → 5. Seed data, users, problems pages, tests → 6. Docs.
Each step is usable on its own. Seed data gives a working demo store from day one.

## Phase G: Implementation governance

- The build spec (`StockSync_Basic_Prompt.md`) is the contract. Choices made where the spec was open are recorded in `DECISIONS.md`.
- 22 automated tests (the 19 from the spec, plus 3 Portal checks) cover the risk formula, both chains, idempotency, outage catch-up, security, and role menus.
- Every change is logged on one line with time, request ID, and who made it.

## Phase H: Architecture change management

- Risk thresholds and weights can change without code: the Manager edits them in the Portal, and each change is recorded in `SettingsChange`.
- New products and suppliers need no code changes. A new service would get its own database, its own API key, and a Portal menu entry.

## Requirements management

Requirements live in the build spec, and each one maps to a test or a demo step in the README. A change to a requirement updates the spec, the test, and `DECISIONS.md` together.
