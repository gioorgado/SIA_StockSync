# Decisions

Choices made where the build spec left room, the simplest option in each case.

1. **One Portal in front of API-only services.** A single login and a role-based menu replace four separate web apps. The services still check the role on every call, using the `X-User`/`X-Role` headers the Portal sends with its key.
2. **Addresses use `127.0.0.1`, not `localhost`.** On Windows, `localhost` tries IPv6 first and adds about 2 seconds to every call.
3. **App-to-app calls connect within 1 second.** A stopped service is detected fast. Within one page load, the Portal remembers which services are down and skips them. The Manager's health checks run in parallel.
4. **All times are timezone-aware UTC.** Pages show "UTC". The installed SQLModel requires timezone-aware datetimes.
5. **The checkout cart is kept in the Portal session cookie.** It needs no table and is cleared after the sale.
6. **401 and 403 answers also mark an outgoing call FAILED.** Besides 400/404/409/422, these are configuration problems that a retry won't fix, so they show under "Needs attention" on their area's page instead of retrying forever.
7. **The repeat check for telemetry uses `Reading.idempotency_key`** (unique), not `ProcessedRequest`. The reading itself is the record.
8. **A late reading** (older than the newest scored one) is saved but **not scored at all**, so the latest score and alerts are unaffected.
9. **The trend window includes the current reading:** the last 6 scores since `baseline_at`, counting this one.
10. **Top factors** are ranked by the points each metric adds to the score: sub-score × scaled category weight ÷ the number of metrics in its category.
11. **The first alert email** sets `last_emailed_score` when it is queued, and `last_emailed_at` when it is sent. The 24-hour check uses `created_at` until an email has gone out.
12. **Escalation emails** go to `MAINTENANCE_EMAIL, MANAGER_EMAIL` as one email with both addresses.
13. **Inventory has no "add item" form.** Items come only from the POS product sync (and `seed.py`), so every stock item is a sellable product.
14. **Stock Clerks may read the supplier list** (read only), so the item page can show a supplier drop-down. If Supplier is down, the page falls back to typing the supplier ID.
15. **Seed passwords** must be set in `.env`; `seed.py` refuses to run without them. New users need passwords of 8 or more characters.
16. **Without `SESSION_SECRET`** the Portal uses a random secret, so logins last only until it restarts.
17. **Product sync idempotency key:** `product-<sku>-<updated_at>`, where `updated_at` is a new column on `Product`, stamped to the microsecond.
18. **The telemetry agent's queue file** is `data/telemetry_queue.json`, set by `TELEMETRY_QUEUE`. Readings answered with a 4xx error are dropped (and logged), since resending won't fix them.
19. **Device age** in months is days since install ÷ 30.44.
20. **No Procurement Officer role (changed 2026-12-06).** In a small store the owner does the purchasing, so Purchase orders and Suppliers are Manager-only. There were then four roles: Manager, Cashier, Stock Clerk, Technician (see 27).
21. **Few pages (changed 2026-12-06).** Related things share one page. The Cashier, Stock Clerk, and Technician get their whole area on the Dashboard. The Manager has Dashboard, Sales, Stock, Purchasing, Equipment, and Admin. There is no separate Problems page: failed calls and emails appear in a "Needs attention" box at the top of their area's page.
22. **Light theme always.** Pico's automatic dark mode is turned off (`data-theme="light"`). Status colours are a dot plus a word (Low risk / Medium risk / High risk, Low / OK / Negative, Sent / Failed), never colour alone. Status hues: good `#0aac23`, warning `#fbb315`, critical `#dc3c3d`. The accent is blue `#257de0`.
23. **The equipment board refreshes with a few lines of plain script** instead of `<meta refresh>`, so it never reloads while someone is typing or has a section open. Without JavaScript, `<meta refresh>` still applies.
24. **The device score chart is drawn on the server as SVG** (no chart library). Each dot has a hover tooltip and a larger hit area, and a "Show as a table" view lists the same numbers.
25. **After a form, the Portal goes back to the page the form was on** (from the browser's Referer, same site only), so the same form works from a dashboard or from the Manager's area page.
26. **Sidebar instead of a top bar (2026-12-06)**, with an "On this page" list built from each page's sections. On narrow screens it moves above the content.
27. **No Technician role (changed 2026-12-10).** The Manager looks after equipment: the risk board, alerts, maintenance, and devices are Manager-only. Alert emails go to `MAINTENANCE_EMAIL` (the outside repair contact). There are three roles: Manager, Cashier, Stock Clerk. A maintenance record keeps who did it in `performedBy` (the database column is still named `technician`). Old accounts whose role no longer exists can't log in.
27. **POS has a summary endpoint** (`GET /api/v1/sales/summary`) for the dashboards, instead of the Portal adding up the 200 most recent sales, so the 7-day totals are exact.
28. **Stock import is read by the Portal, applied by Inventory.** The Portal parses the file and shows a preview; Inventory applies the rows in one transaction (all or nothing). The confirmed rows travel in a hidden form field (no server-side upload storage), and a one-time Idempotency-Key makes a double-click harmless.
29. **The import can add new products (Manager only), but POS stays the owner of products.** A row with a new SKU, a Name, and a Price is first created in POS (with its price); then Inventory's import creates the stock item if POS's own product sync hasn't yet, so the quantity can be applied straight away. That keeps decision 13 true: every stock item is a POS product. The Stock Clerk can't add products or prices, so new SKUs in their file are skipped. Existing products are never renamed or repriced by an import. Imports don't trigger reorders, the same as manual adjustments; the next sale does.
30. **Import file rules:** `.xlsx`/`.xlsm` (first sheet) or `.csv` (comma, semicolon, or tab; UTF-8 or Windows encoding), up to 2 MB and 2000 rows. Old `.xls` is refused with Save As instructions. Quantities must be whole numbers ("12.0" is accepted).
31. **The import form has its own page** (`/stock/import`), opened by the button at the top of the Stock page, so the Stock page stays focused on problems and stock levels.
