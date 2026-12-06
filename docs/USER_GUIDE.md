# StockSync user guide

Open the Portal at **http://127.0.0.1:8000** (or the address your manager gives you) and log in. You have one account for everything.

**Your Dashboard is your workspace.** Cashiers, Stock Clerks, and Technicians find everything they need on their Dashboard, with no other pages to look for. The Manager has a few more pages in the menu.

The **sidebar** on the left has the menu, an **On this page** list that jumps to each section, and Log out at the bottom. Each page starts with a row of headline numbers.

Colours always come with a word: a green dot means OK or low risk, amber means it needs a look, and red means act now. If something fails to send, a **Needs attention** box appears at the top of the page, with a Retry or Resend button.

If a page says "*X* is unavailable, try again shortly", that part of the system is restarting. Other pages keep working.

## Cashier

Your Dashboard is the **checkout**.
- Type or scan a SKU into the box and press **Enter**, or click **Add** next to a product. Change a quantity and click **Set**, or click **Remove**. Click **Complete sale**.
- The **receipt** opens next. Click **Print** for a paper copy, or **New sale** to continue.
- **My recent sales** sits below the checkout. **Synced** means stock has been updated. **Waiting** means Inventory is catching up; nothing is lost.

## Stock Clerk

Your Dashboard shows **stock problems** first, then **stock levels**.
- **Stock problems:** unknown SKUs, negative stock, and low items with no supplier. Fix the cause, then click **Mark reviewed**. Switch to **All** to see past problems.
- **Stock levels** puts low items first. The bar shows how much is in stock; the small mark on it is the reorder point. **Low** means at or below that point, and a purchase order is requested automatically. **Negative** means more was sold than was on record; count the shelf and adjust.
- Click an item to:
  - **Record a delivery:** the quantity received, plus the PO number if you have it. This also closes the purchase order.
  - **Adjust stock:** for damage or count corrections (e.g. `-2`, "damaged"). Always give a reason.
  - **Reorder settings:** the reorder level, how many to order, and the supplier.

**Import stock from Excel or a CSV file** (the **Import stock from a file** button at the top of the Stock page opens the Import page):
1. Optional: click **Download a template with every item**. It lists every item with its current quantity; open it in Excel, fill in the quantities, and save it as `.xlsx` or `.csv`.
2. Choose the file, and choose what the quantities mean:
   - **Goods received:** they are added to stock, like recording a delivery. Fill in "PO number" to close that purchase order too.
   - **Stock count:** they are what is on the shelf now, and they replace what is recorded.
3. Click **Check the file**. You see every row: the quantity now, after the import, and the change. Rows with a problem (unknown SKU, a SKU listed twice, a quantity that isn't a whole number) are marked **Skipped**, with the reason.
4. Click **Import N rows** to apply the OK rows, or **Cancel**. Nothing changes before you confirm.

The file needs a first row naming the columns. **SKU** and **Quantity** are required; **Reorder at**, **Reorder qty**, **Supplier** (its name or number), and **PO number** are optional. Old `.xls` files: in Excel, use Save As → `.xlsx`.

**New products** can only be added by the Manager (rows with a new SKU are skipped for the Stock Clerk).

## Technician

Your Dashboard is the **equipment** board. It refreshes every 10 seconds, but never while you are typing.
- One card per device, highest risk first: **Low risk** (green), **Medium risk** (amber, "Inspection recommended"), or **High risk** (red). Each card shows the score out of 100, a bar marked at 40 and 70, and the top factor.
- A high score opens an **alert** and emails you. Click **Acknowledge** so the system knows you are on it; this stops the repeat emails.
- Click a device's name to see its **score-trend chart** (hover a dot for its time and score), what is driving the score with a suggested action, and its alert and maintenance history. When you have fixed it, **Record maintenance**. This closes the alert, and the device's history starts fresh.
- **Register a device** and **Alert emails** are collapsible sections at the bottom of the Dashboard.
- If an alert is not acknowledged within 24 hours, it is emailed again, to you and the Manager.

## Manager

Your **Dashboard** is an overview: tiles for sales today, items low on stock, open purchase orders, and equipment risk, plus the health of each service; a **sales chart for the last 7 days** (hover a bar for the day's total, or show it as a table); **today's top sellers**; the **items lowest on stock**; **equipment risk**; **open purchase orders**; **recent sales**; and a **Needs attention** list. Click a tile or a "→" link to open that area.

| Menu | What is on it |
|---|---|
| **Sales** | The checkout, every cashier's recent sales, and **Products and prices** (add products; change names, prices, and whether they are for sale). New products appear in Inventory automatically, with quantity 0. |
| **Stock** | The same page the Stock Clerk works from, including **Import stock from a file**. Your import can also **add new products**: add rows with a new SKU, a **Name**, and a **Price** (and optionally Reorder at and Supplier). The preview marks them **New product**; when you confirm, they are added to Products (for sale at that price) and to Stock with the quantity from the file. Existing products keep their name and price. |
| **Purchasing** | **Purchase orders**, with a status filter, and **Suppliers** (add and edit inline). On an order's page, move it along: Sent → Confirmed → Received, or Cancel it. An order stays Created until its email goes out; if the email fails 5 times, fix the address or mail settings and click **Resend email**. |
| **Equipment** | The same board the Technician works from, plus **Risk settings**: each metric's healthy and critical level and each category's weight (weights must add up to 1.0). Every change is recorded with who made it. |
| **Admin** | **Users** (add users, reset passwords, deactivate users; deactivated users can't log in) and **System status** (each service's health, and how many calls and emails are waiting, sent, or failed). |
