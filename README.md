# StockSync

A complete, basic retail system for one small store. Staff use one web **Portal**, which has one login, one dashboard, and a menu that shows only what each role may use. Behind it, four small services do the work, each with its own database:

| App | Port | Owns |
|---|---|---|
| Portal | 8000 | Users, login, every web page |
| POS | 8001 | Products, prices, cashier sales |
| Inventory | 8002 | Stock levels, stock history, reorder settings |
| Supplier | 8003 | Suppliers, purchase orders, supplier emails |
| Equipment | 8004 | Devices, readings, risk scores, alerts, maintenance |

Two chains run automatically:
1. **Sell-to-Replenish:** a sale lowers stock (exactly once). Low stock creates a purchase order, which is emailed to the supplier. Recording the delivery closes the order.
2. **Monitor-to-Maintain:** device readings get a risk score. A HIGH score opens an alert and emails the technician. The technician acknowledges it and records maintenance, which closes the alert.

If one service stops, the others keep working (checkout included), and everything catches up when it comes back.

## Setup

Needs Python 3.12.

```bash
pip install -r requirements.txt
cp .env.example .env        # then change every "change-me" value
python seed.py              # demo products, suppliers, devices, and users
```

`seed.py` is safe to run more than once. It is a one-time setup script, and it is the only code that writes straight into every app's database. Everywhere else, apps only talk to each other over HTTP.

## Run

**Without Docker:**
```bash
python run_all.py                    # all five apps
python run_all.py --simulate         # ...plus the telemetry simulator
python run_all.py --skip inventory   # leave one out, to see the catch-up
```

**With Docker:**
```bash
docker compose up --build -d
docker compose --profile setup run --rm seed     # once
docker compose --profile demo up -d telemetry    # optional simulator
```

Open **http://127.0.0.1:8000**.

Emails: with `SMTP_HOST` empty in `.env`, emails are printed to the console instead of being sent. Fill in the `SMTP_*` settings to send real email.

## Log in

`seed.py` creates one account per role, each with the password set in `.env`. The local dev `.env` uses **`12345678`** for all four; change it before anyone else uses the system. Each person has **one account for the whole system**.

| Username | Role | What they see |
|---|---|---|
| `manager` | Manager (owner) | Menu: Dashboard (overview), Sales, Stock, Purchasing, Equipment, Admin |
| `cashier` | Cashier | Dashboard = checkout and own recent sales |
| `clerk` | Stock Clerk | Dashboard = stock problems and stock levels |
| `technician` | Technician | Dashboard = device risk cards, alerts, register a device |

## Demo

**Chain 1: Sell-to-Replenish**
1. Log in as `cashier`. On the Dashboard, type `SKU-2040` (Instant Noodles: 6 in stock, reorder at 5) and press Enter, then **Complete sale**. The receipt appears.
2. Log in as `clerk`. On the Dashboard, noodles are now listed first with a **Low** badge.
3. Log in as `manager` and open **Purchasing**. `PO-0001` for 40 noodles is **Sent**; its page shows the email (printed in the console in dev mode). Selling more noodles does not create a second order.
4. As `clerk`, open the noodles item and **Record a delivery** of 40 with PO number `PO-0001`. Stock goes to 45, and the order becomes **Received**.
   Or import it: click **Import stock from a file**, download the template, change the noodles quantity to 40 and add `PO-0001`, keep only that row, and upload it as **Goods received**. Check the preview, then confirm.

**Catch-up after an outage**
1. Stop Inventory (`python run_all.py --skip inventory`, or `docker compose stop inventory`).
2. Make a sale. It still works, and the recent sales list shows it as **Waiting**. As `manager`, the dashboard shows **Inventory down**, and the rest of the dashboard still works.
3. Start Inventory again. Within about 10 seconds the sale turns **Synced**, and the stock goes down.

**Chain 2: Monitor-to-Maintain**
1. Run the simulator (`python telemetry/agent.py --simulate`, or `run_all.py --simulate`).
2. Log in as `technician` (the Dashboard refreshes every 10 seconds). `EQ-POS-01` stays **Low risk**. `EQ-PRN-01` is **High risk** (printer errors), and one alert email goes out. `EQ-POS-02` slowly goes Low → Medium ("Inspection recommended", at about reading 11) → High (at about reading 21). Open it to see its score-trend chart.
3. Click **Acknowledge** on the printer, then open it and **Record maintenance**. The alert is **Resolved**, and its history starts fresh.

## Tests

```bash
pytest
```
The 36 tests include all 19 from the spec, plus the stock import (reading CSV and Excel files, the all-or-nothing import, adding new products, and the upload → preview → confirm flow). They run all five apps in one process, with in-process routing in place of the network and a fake mailbox.

## Docs

- [docs/USER_GUIDE.md](docs/USER_GUIDE.md): one short section per role
- [docs/API.md](docs/API.md): every endpoint, with examples
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): TOGAF phases and a diagram
- [docs/DECISIONS.md](docs/DECISIONS.md): choices made where the spec was open
- [StockSync_Basic_Prompt.md](StockSync_Basic_Prompt.md): the full build spec
