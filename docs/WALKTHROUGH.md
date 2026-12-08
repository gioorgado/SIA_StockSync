# StockSync — Feature Walkthrough by Role

## Overview

StockSync has four roles: Manager, Cashier, Stock Clerk and Technician. Everyone uses one web Portal with one login, and the menu shows only what that role may use. The Cashier, Stock Clerk and Technician do all their work on their Dashboard. The Manager also gets Sales, Stock, Purchasing, Equipment and Admin pages.

**Logging in.** Open the Portal at http://127.0.0.1:8000 and sign in. The demo data from `seed.py` creates one account per role:

| Username | Role | Home screen |
| --- | --- | --- |
| `manager` | Manager (owner) | Overview dashboard plus the full menu |
| `cashier` | Cashier | Checkout and own recent sales |
| `clerk` | Stock Clerk | Stock problems and stock levels |
| `technician` | Technician | Equipment risk board |

In local development all four accounts use the password set in `.env` (`12345678`). Change it before anyone else uses the system.

**Common to every screen**

- The left sidebar holds the menu, an **On this page** list of sections, and **Log out**.
- Each page opens with a row of headline numbers.
- Status colours always come with a word: green is OK, amber needs a look, red means act now.
- If something fails to send, a **Needs attention** box appears at the top with **Retry** or **Resend**.
- "*X* is unavailable, try again shortly" means that service is restarting; other pages keep working.

## Cashier walkthrough

The Cashier's Dashboard is the checkout. Each sale lowers stock automatically and can trigger a reorder.

1. Log in as `cashier`. The checkout opens.
2. Type or scan a SKU and press **Enter**, or click **Add** next to a product.
3. Change a quantity and click **Set**, or click **Remove** to drop a line.
4. Click **Complete sale**. The receipt opens.
5. Click **Print** for a paper copy, or **New sale** to start again.
6. Check **My recent sales** below the checkout:
    - **Synced**: stock has been updated.
    - **Waiting**: Inventory is catching up. Nothing is lost.

## Stock Clerk walkthrough

The Stock Clerk's Dashboard shows stock problems first, then stock levels.

1. Log in as `clerk`.
2. Review **Stock problems**: unknown SKUs, negative stock, and low items with no supplier. Fix the cause, then click **Mark reviewed**. Switch to **All** to see past problems.
3. Scan **Stock levels**. Low items are listed first.
    - The bar shows stock on hand; the small mark is the reorder point.
    - **Low** means at or below the reorder point. A purchase order is requested automatically.
    - **Negative** means more was sold than recorded. Count the shelf and adjust.
4. Click an item to work on it:
    - **Record a delivery**: quantity received, plus the PO number if known. This also closes the purchase order.
    - **Adjust stock**: for damage or count corrections, such as `-2` with the reason "damaged". A reason is always required.
    - **Reorder settings**: reorder level, order quantity and supplier.
5. Import stock from a spreadsheet with **Import stock from a file**:
    1. Optional: **Download a template with every item**, fill in quantities, and save as `.xlsx` or `.csv`.
    2. Choose the file and what the quantities mean: **Goods received** (added to stock; a PO number closes that order) or **Stock count** (replaces the recorded quantity).
    3. Click **Check the file**. The preview shows each row's quantity now, after import, and the change. Bad rows are marked **Skipped** with the reason.
    4. Click **Import N rows** to apply, or **Cancel**. Nothing changes until you confirm.

The file needs a header row. **SKU** and **Quantity** are required; **Reorder at**, **Reorder qty**, **Supplier** and **PO number** are optional. Rows with a new SKU are skipped for the Stock Clerk.

## Technician walkthrough

The Technician's Dashboard is the equipment board. It refreshes every 10 seconds, but not while you are typing.

1. Log in as `technician`.
2. Read the device cards, highest risk first. Each shows a score out of 100, a bar marked at 40 and 70, and the top factor:
    - **Low risk** (green)
    - **Medium risk** (amber, "Inspection recommended")
    - **High risk** (red)
3. A high score opens an alert and emails you. Click **Acknowledge** to show you are on it and stop repeat emails.
4. Click a device name to open its detail page: the score-trend chart (hover a dot for time and score), what drives the score with a suggested action, and its alert and maintenance history.
5. After fixing the device, click **Record maintenance**. This closes the alert and starts the device's history fresh.
6. Use the collapsible sections at the bottom of the Dashboard to **Register a device** or manage **Alert emails**.

An alert not acknowledged within 24 hours is emailed again, to the Technician and the Manager.

## Manager walkthrough

The Manager sees the whole store: an overview Dashboard plus five menu pages.

1. Log in as `manager`. The **Dashboard** shows:
    - Tiles for sales today, items low on stock, open purchase orders, equipment risk, and the health of each service.
    - A sales chart for the last 7 days (hover a bar for the total, or show it as a table).
    - Today's top sellers, items lowest on stock, equipment risk, open purchase orders, recent sales, and a **Needs attention** list.
    - Click any tile or "→" link to open that area.
2. **Sales**: the checkout, every cashier's recent sales, and **Products and prices**. Add products and change names, prices and whether they are for sale. New products appear in Inventory with quantity 0.
3. **Stock**: the same page the Stock Clerk uses, including import. The Manager's import can also add new products: rows with a new SKU, a **Name** and a **Price** are marked **New product** in the preview and added to Products and Stock on confirm.
4. **Purchasing**: purchase orders with a status filter, and suppliers (add and edit inline).
    - On an order's page, move it Sent → Confirmed → Received, or Cancel it.
    - An order stays Created until its email goes out. After 5 failed sends, fix the address or mail settings and click **Resend email**.
5. **Equipment**: the Technician's board plus **Risk settings**: each metric's healthy and critical level, and each category's weight (weights must add up to 1.0). Every change records who made it.
6. **Admin**:
    - **Users**: add users, reset passwords, and deactivate users. Deactivated users cannot log in. New passwords need 8+ characters.
    - **System status**: each service's health, and counts of calls and emails waiting, sent or failed.

## Permissions at a glance

Only the Manager can reach every area. The other three roles each own one area.

| Feature | Cashier | Stock Clerk | Technician | Manager |
| --- | --- | --- | --- | --- |
| Checkout, receipts, recent sales | Yes | — | — | Yes |
| Add products, change prices | — | — | — | Yes |
| Stock levels, deliveries, adjustments, reorder settings | — | Yes | — | Yes |
| Import stock from a file | — | Yes (existing SKUs only) | — | Yes (can add new products) |
| Retry failed stock updates | — | Yes | — | Yes |
| Retry failed sales calls | — | — | — | Yes |
| Purchase orders and suppliers | — | — | — | Yes |
| Equipment board, acknowledge alerts, record maintenance, register devices | — | — | Yes | Yes |
| Resend equipment alert emails | — | — | Yes | Yes |
| Risk settings | — | — | — | Yes |
| Users and system status (Admin) | — | — | — | Yes |

Opening a page outside your role shows "Your role does not have access to this page."
