"""Portal (port 8000): the one place staff log in. It holds only users; all business data comes from the
four services' APIs.

Pages are merged by area so there are few of them:
- Cashier, Stock Clerk, Technician: everything they need is on their Dashboard.
- Manager: Dashboard (overview), Sales, Stock, Purchasing, Equipment, Admin.
Detail pages (receipt, stock item, purchase order, device, risk settings) open from those."""
import contextvars
import csv
import io
import json
import os
import uuid
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlmodel import select
from starlette.middleware.sessions import SessionMiddleware

from common import http
from common.config import env, now
from common.db import Database
from common.middleware import CorrelationIdMiddleware, correlation_id, get_logger, log_change
from common.security import CASHIER, MANAGER, ROLES, STOCK_CLERK, TECHNICIAN
from portal import importer
from portal.models import User, check_password, hash_password

HERE = os.path.dirname(__file__)
DB = Database(env("PORTAL_DB", "data/portal.db"), [User])
log = get_logger("portal")

SERVICES = {
    "pos": ("POS", "POS_URL", "http://127.0.0.1:8001"),
    "inventory": ("Inventory", "INVENTORY_URL", "http://127.0.0.1:8002"),
    "supplier": ("Supplier", "SUPPLIER_URL", "http://127.0.0.1:8003"),
    "equipment": ("Equipment", "EQUIPMENT_URL", "http://127.0.0.1:8004"),
}

# One list builds the whole menu: (label, url, roles allowed)
MENU = [
    ("Dashboard", "/", ROLES),
    ("Sales", "/sales", [MANAGER]),
    ("Stock", "/stock", [MANAGER]),
    ("Purchasing", "/purchasing", [MANAGER]),
    ("Equipment", "/equipment", [MANAGER]),
    ("Admin", "/admin", [MANAGER]),
]

# Which areas each role may open (the Cashier, Stock Clerk, and Technician see theirs on the Dashboard)
SALES_ROLES = [CASHIER, MANAGER]
STOCK_ROLES = [STOCK_CLERK, MANAGER]
EQUIPMENT_ROLES = [TECHNICIAN, MANAGER]


def menu_for(role: str) -> list[tuple[str, str]]:
    return [(label, url) for label, url, roles in MENU if role in roles]


# ---------- app ----------

@asynccontextmanager
async def lifespan(app):
    DB.create_tables()
    yield


app = FastAPI(title="StockSync Portal", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=env("SESSION_SECRET") or secrets.token_hex(32),
                   session_cookie="stocksync_session", same_site="lax")
app.add_middleware(CorrelationIdMiddleware)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
templates.env.filters["money"] = lambda v: f"{(v or 0):,.2f}"
templates.env.filters["device_type"] = lambda v: DEVICE_TYPE_LABELS.get(v, v)
templates.env.filters["when"] = lambda v: (v or "").replace("T", " ").replace("Z", "")[:16]

# Services found down while building the current page, so the rest of the page skips them instead of waiting again
down_this_request: contextvars.ContextVar[set | None] = contextvars.ContextVar("down_this_request", default=None)


@app.middleware("http")
async def track_down_services(request: Request, call_next):
    token = down_this_request.set(set())
    try:
        return await call_next(request)
    finally:
        down_this_request.reset(token)


# ---------- errors that become pages ----------

class LoginRequired(Exception):
    pass


class NotAllowed(Exception):
    pass


class ServiceDown(Exception):
    def __init__(self, service: str):
        self.service = service


class ApiFailed(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc):
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target)}", status_code=303)


@app.exception_handler(NotAllowed)
async def _not_allowed(request: Request, exc):
    return render(request, "message.html", {"title": "Not allowed",
                                           "text": "Your role does not have access to this page."}, status=403)


@app.exception_handler(ServiceDown)
async def _service_down(request: Request, exc: ServiceDown):
    return render(request, "message.html", {"title": f"{exc.service} is unavailable",
                                           "text": f"{exc.service} is unavailable, try again shortly."}, status=503)


@app.exception_handler(ApiFailed)
async def _api_failed(request: Request, exc: ApiFailed):
    titles = {403: "Not allowed", 404: "Not found"}
    return render(request, "message.html", {"title": titles.get(exc.status, "Something went wrong"),
                                           "text": exc.message}, status=exc.status if exc.status >= 400 else 500)


# ---------- helpers ----------

def current_user(request: Request) -> dict | None:
    data = request.session.get("user")
    if not data:
        return None
    with DB.session() as s:
        user = s.get(User, data["id"])
        if not user or not user.active:
            request.session.clear()
            return None
        return {"id": user.id, "username": user.username, "full_name": user.full_name, "role": user.role}


def need(request: Request, *roles) -> dict:
    """Return the logged-in user, or redirect to login, or show 403 if the role is not allowed."""
    user = current_user(request)
    if not user:
        raise LoginRequired()
    if roles and user["role"] not in roles:
        raise NotAllowed()
    return user


def api(user: dict, service: str, method: str, path: str, body=None, params=None, extra_headers=None):
    """Call a service as this user. Returns the JSON data, or raises ServiceDown / ApiFailed."""
    name, url_key, default = SERVICES[service]
    down = down_this_request.get()
    if down is not None and service in down:
        raise ServiceDown(name)
    headers = {"X-API-Key": env("PORTAL_API_KEY"), "X-User": user["username"], "X-Role": user["role"],
               "X-Correlation-ID": correlation_id.get(), **(extra_headers or {})}
    try:
        status, data = http.send(method, env(url_key, default) + path, body, headers, params)
    except Exception:
        status, data = 503, None
    if status == 503:
        if down is not None:
            down.add(service)
        raise ServiceDown(name)
    if status >= 400:
        message = data.get("error") if isinstance(data, dict) else str(data)
        raise ApiFailed(status, message or f"{name} returned {status}")
    return data


def flash(request: Request, text: str, kind: str = "ok"):
    request.session.setdefault("flash", []).append([kind, text])


def render(request: Request, name: str, context: dict | None = None, status: int = 200):
    user = current_user(request)
    ctx = {"user": user, "menu": menu_for(user["role"]) if user else [],
           "flashes": request.session.pop("flash", []), "path": request.url.path}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def back(request: Request, default: str) -> RedirectResponse:
    """After a form: go back to the page the form was on (same site only), else to `default`."""
    referer = urlparse(request.headers.get("referer", ""))
    if referer.path.startswith("/") and referer.netloc in ("", request.url.netloc):
        target = referer.path + (f"?{referer.query}" if referer.query else "")
    else:
        target = default
    return RedirectResponse(target, status_code=303)


def go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def try_action(request: Request, ok_text: str, fn):
    """Run an API action from a form; show its error as a message instead of an error page."""
    try:
        result = fn()
        if ok_text:
            flash(request, ok_text)
        return result
    except ApiFailed as exc:
        flash(request, exc.message, "error")
    except ServiceDown as exc:
        flash(request, f"{exc.service} is unavailable, try again shortly.", "error")
    return None


def to_int(text: str, default=None):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def to_float(text: str, default=None):
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return default


@app.get("/health")
def health():
    if not DB.ok():
        return JSONResponse({"status": "down", "service": "portal"}, status_code=503)
    return {"status": "ok", "service": "portal"}


# ---------- login ----------

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    return render(request, "login.html", {"next": next})


@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    with DB.session() as s:
        user = s.exec(select(User).where(User.username == username.strip())).first()
        if not user or not user.active or not check_password(password, user.password_hash):
            return render(request, "login.html", {"next": next, "error": "Wrong username or password"}, status=401)
        request.session.clear()
        request.session["user"] = {"id": user.id}
    log_change(log, username, "logged in")
    return go(next if next.startswith("/") and not next.startswith("//") else "/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return go("/login")


# ---------- dashboard ----------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, status: str = "", problems: str = "OPEN"):
    """Each role's home. The Cashier, Stock Clerk, and Technician get their whole area here."""
    user = need(request)
    role = user["role"]
    if role == CASHIER:
        return render(request, "sales.html", sales_context(request, user))
    if role == STOCK_CLERK:
        return render(request, "stock.html", stock_context(user, problems))
    if role == TECHNICIAN:
        return render(request, "equipment.html", equipment_context(user))
    return render(request, "overview.html", overview_context(user))


def tile(fn) -> dict | None:
    """One dashboard tile; None if its service is unavailable."""
    try:
        return fn()
    except (ServiceDown, ApiFailed):
        return None


def overview_context(user: dict) -> dict:
    health = service_health()  # first, so the tiles skip services that are down

    def sales():
        summary = api(user, "pos", "GET", "/api/v1/sales/summary", params={"days": 7})
        recent = api(user, "pos", "GET", "/api/v1/sales")[:6]
        failed = api(user, "pos", "GET", "/api/v1/pending-calls", params={"status": "FAILED"})
        week = summary["days"]
        return {"count": summary["today"]["count"], "total": summary["today"]["total"],
                "items_sold": summary["today"]["items"], "waiting": summary["waiting"], "failed": len(failed),
                "week_total": round(sum(d["total"] for d in week), 2), "week_count": sum(d["count"] for d in week),
                "chart": sales_chart(week), "top": summary["topSellers"], "recent": recent,
                "top_max": max([r["quantity"] for r in summary["topSellers"]] or [1])}

    def stock():
        items = api(user, "inventory", "GET", "/api/v1/inventory/items")
        problems = api(user, "inventory", "GET", "/api/v1/inventory/problems", params={"status": "OPEN"})
        failed = api(user, "inventory", "GET", "/api/v1/pending-calls", params={"status": "FAILED"})
        # the items closest to (or past) their reorder point, as a share of it
        lowest = sorted(items, key=lambda i: (i["quantity"] / max(i["reorderThreshold"], 1), i["sku"]))[:5]
        return {"items": len(items), "low": sum(1 for i in items if i["low"]), "problems": len(problems),
                "failed": len(failed), "lowest": lowest, "scale": max([i["quantity"] for i in items] or [1])}

    def purchasing():
        pos = api(user, "supplier", "GET", "/api/v1/supplier/purchase-orders")
        failed = api(user, "supplier", "GET", "/api/v1/emails", params={"status": "FAILED"})
        by_status = {s: sum(1 for p in pos if p["status"] == s) for s in ("CREATED", "SENT", "CONFIRMED")}
        open_orders = [p for p in pos if p["status"] in by_status][:5]
        return {"open": sum(by_status.values()), "by_status": by_status, "failed": len(failed),
                "open_orders": open_orders, "recent": pos[:5]}

    def equipment():
        devices = api(user, "equipment", "GET", "/api/v1/equipment/risk-summary")
        failed = api(user, "equipment", "GET", "/api/v1/emails", params={"status": "FAILED"})
        levels = {lv: sum(1 for d in devices if d["risk"] and d["risk"]["level"] == lv) for lv in ("LOW", "MEDIUM", "HIGH")}
        order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        devices.sort(key=lambda d: (order.get(d["risk"]["level"], 3) if d["risk"] else 3, d["id"]))
        return {"devices": len(devices), "levels": levels, "no_data": sum(1 for d in devices if not d["risk"]),
                "alerts": sum(1 for d in devices if d["activeAlert"]), "failed": len(failed), "list": devices[:5]}

    return {"health": health, "sales": tile(sales), "stock": tile(stock), "purchasing": tile(purchasing),
            "equipment": tile(equipment)}


def sales_chart(days: list[dict]) -> dict:
    """Geometry for the 'sales per day' bar chart, in a 700 x 210 drawing. Today's bar is in the accent colour;
    earlier days are a lighter step of the same blue. Bars are at most 28 units wide with rounded tops."""
    left, right, top, bottom = 44, 690, 18, 176
    peak = max([d["total"] for d in days] or [0])
    nice = next((n for n in (5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000) if n >= peak), peak or 5)
    slot = (right - left) / max(len(days), 1)
    width = min(28, slot * 0.6)
    y = lambda v: round(bottom - (bottom - top) * v / nice, 1)  # noqa: E731
    bars = []
    for i, d in enumerate(days):
        day = datetime.fromisoformat(d["date"])
        x = round(left + slot * i + (slot - width) / 2, 1)
        height = round(bottom - y(d["total"]), 1)
        bars.append({"x": x, "cx": round(x + width / 2, 1), "y": y(d["total"]), "height": height, "w": round(width, 1),
                     "label": day.strftime("%a %d").replace(" 0", " "), "total": d["total"], "count": d["count"],
                     "today": i == len(days) - 1, "date": day.strftime("%a %d %b").replace(" 0", " ")})
    grid = [{"v": v, "y": y(v)} for v in (0, nice / 2, nice)]
    return {"bars": bars, "grid": grid, "left": left, "right": right, "bottom": bottom}


def check_health(service: str) -> bool:
    name, url_key, default = SERVICES[service]
    try:
        status, _ = http.send("GET", env(url_key, default) + "/health")
        return status == 200
    except Exception:
        return False


def service_health() -> list[dict]:
    """Check the four services at the same time. Services that are down are skipped for the rest of the page."""
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
        results = dict(zip(SERVICES, pool.map(check_health, SERVICES)))
    down = down_this_request.get()
    if down is not None:
        down.update(s for s, ok in results.items() if not ok)
    return [{"name": "Portal", "ok": DB.ok()}] + [{"name": SERVICES[s][0], "ok": ok} for s, ok in results.items()]


# ---------- Sales: checkout, sales list, products (POS) ----------

def cart_lines(request: Request, products: list[dict]):
    by_sku = {p["sku"]: p for p in products}
    lines = []
    for sku, qty in request.session.get("cart", {}).items():
        p = by_sku.get(sku)
        if p:
            lines.append({"sku": sku, "name": p["name"], "price": p["price"], "quantity": qty,
                          "lineTotal": round(p["price"] * qty, 2)})
    return lines, round(sum(line["lineTotal"] for line in lines), 2)


def sales_context(request: Request, user: dict, waiting: bool = False) -> dict:
    products = api(user, "pos", "GET", "/api/v1/products")
    lines, total = cart_lines(request, products)
    sales = api(user, "pos", "GET", "/api/v1/sales", params={"synced": "false"} if waiting else None)
    summary = api(user, "pos", "GET", "/api/v1/sales/summary", params={"days": 7})
    ctx = {"products": products, "lines": lines, "total": total, "sales": sales[:30], "waiting": waiting,
           "summary": summary, "top_max": max([r["quantity"] for r in summary["topSellers"]] or [1])}
    if user["role"] == MANAGER:
        ctx["all_products"] = api(user, "pos", "GET", "/api/v1/products", params={"all": "true"})
        ctx["failed_calls"] = api(user, "pos", "GET", "/api/v1/pending-calls", params={"status": "FAILED"})
    return ctx


@app.get("/sales", response_class=HTMLResponse)
def sales_page(request: Request, waiting: bool = False):
    user = need(request, *SALES_ROLES)
    return render(request, "sales.html", sales_context(request, user, waiting))


@app.post("/sales/cart/add")
def cart_add(request: Request, sku: str = Form(""), quantity: str = Form("1")):
    user = need(request, *SALES_ROLES)
    sku = sku.strip().upper()
    products = {p["sku"]: p for p in api(user, "pos", "GET", "/api/v1/products")}
    qty = to_int(quantity, 1)
    if sku not in products:
        flash(request, f"Unknown SKU {sku or '(empty)'}", "error")
    elif qty < 1:
        flash(request, "Quantity must be at least 1", "error")
    else:
        cart = request.session.get("cart", {})
        cart[sku] = cart.get(sku, 0) + qty
        request.session["cart"] = cart
    return back(request, "/sales")


@app.post("/sales/cart/set")
def cart_set(request: Request, sku: str = Form(...), quantity: str = Form("1")):
    need(request, *SALES_ROLES)
    cart = request.session.get("cart", {})
    qty = to_int(quantity, 0)
    if qty and qty > 0:
        cart[sku] = qty
    else:
        cart.pop(sku, None)
    request.session["cart"] = cart
    return back(request, "/sales")


@app.post("/sales/cart/clear")
def cart_clear(request: Request):
    need(request, *SALES_ROLES)
    request.session["cart"] = {}
    return back(request, "/sales")


@app.post("/sales/checkout")
def complete_sale(request: Request):
    user = need(request, *SALES_ROLES)
    cart = request.session.get("cart", {})
    if not cart:
        flash(request, "The cart is empty", "error")
        return back(request, "/sales")
    items = [{"sku": sku, "quantity": qty} for sku, qty in cart.items()]
    sale = try_action(request, "", lambda: api(user, "pos", "POST", "/api/v1/sales", {"items": items}))
    if not sale:
        return back(request, "/sales")
    request.session["cart"] = {}
    return go(f"/sales/receipt/{sale['id']}")


@app.get("/sales/receipt/{sale_id}", response_class=HTMLResponse)
def receipt(request: Request, sale_id: int):
    user = need(request, *SALES_ROLES)
    sale = api(user, "pos", "GET", f"/api/v1/sales/{sale_id}")
    return render(request, "receipt.html", {"sale": sale, "store": env("STORE_NAME", "StockSync Store")})


@app.post("/sales/products")
def product_add(request: Request, sku: str = Form(""), name: str = Form(""), price: str = Form("")):
    user = need(request, MANAGER)
    body = {"sku": sku, "name": name, "price": to_float(price, -1)}
    try_action(request, f"Product {sku.upper()} added", lambda: api(user, "pos", "POST", "/api/v1/products", body))
    return back(request, "/sales")


@app.post("/sales/products/{sku}")
def product_edit(request: Request, sku: str, name: str = Form(""), price: str = Form(""), active: str = Form("")):
    user = need(request, MANAGER)
    body = {"name": name, "price": to_float(price, -1), "active": bool(active)}
    try_action(request, f"Product {sku} saved", lambda: api(user, "pos", "PUT", f"/api/v1/products/{sku}", body))
    return back(request, "/sales")


# ---------- Stock: stock levels, stock problems, failed calls (Inventory) ----------

def stock_context(user: dict, problems: str = "OPEN") -> dict:
    items = api(user, "inventory", "GET", "/api/v1/inventory/items")
    stock_problems = api(user, "inventory", "GET", "/api/v1/inventory/problems",
                         params={"status": "OPEN"} if problems == "OPEN" else None)
    failed = api(user, "inventory", "GET", "/api/v1/pending-calls", params={"status": "FAILED"})
    return {"items": items, "problems": stock_problems, "show_problems": problems, "failed_calls": failed,
            "low_count": sum(1 for i in items if i["low"])}


@app.get("/stock", response_class=HTMLResponse)
def stock_page(request: Request, problems: str = "OPEN"):
    user = need(request, *STOCK_ROLES)
    return render(request, "stock.html", stock_context(user, problems))


@app.get("/stock/items/{sku}", response_class=HTMLResponse)
def item_page(request: Request, sku: str):
    user = need(request, *STOCK_ROLES)
    item = api(user, "inventory", "GET", f"/api/v1/inventory/items/{sku}")
    try:
        suppliers = api(user, "supplier", "GET", "/api/v1/supplier/suppliers")
    except (ServiceDown, ApiFailed):
        suppliers = None  # the page falls back to typing the supplier ID
    return render(request, "item.html", {"item": item, "suppliers": suppliers})


@app.post("/stock/items/{sku}/receipt")
def item_receipt(request: Request, sku: str, quantity: str = Form(""), po_id: str = Form("")):
    user = need(request, *STOCK_ROLES)
    body = {"quantity": to_int(quantity, 0), "poId": po_id.strip() or None}
    try_action(request, "Delivery recorded",
               lambda: api(user, "inventory", "POST", f"/api/v1/inventory/items/{sku}/receipts", body))
    return back(request, f"/stock/items/{sku}")


@app.post("/stock/items/{sku}/adjust")
def item_adjust(request: Request, sku: str, change: str = Form(""), reason: str = Form("")):
    user = need(request, *STOCK_ROLES)
    body = {"change": to_int(change, 0), "reason": reason}
    try_action(request, "Stock adjusted",
               lambda: api(user, "inventory", "POST", f"/api/v1/inventory/items/{sku}/adjustments", body))
    return back(request, f"/stock/items/{sku}")


@app.post("/stock/items/{sku}/policy")
def item_policy(request: Request, sku: str, threshold: str = Form(""), reorder_quantity: str = Form(""),
                supplier_id: str = Form("")):
    user = need(request, *STOCK_ROLES)
    body = {"reorderThreshold": to_int(threshold, -1), "reorderQuantity": to_int(reorder_quantity, 0),
            "supplierId": to_int(supplier_id)}
    try_action(request, "Reorder settings saved",
               lambda: api(user, "inventory", "PUT", f"/api/v1/inventory/items/{sku}/policy", body))
    return back(request, f"/stock/items/{sku}")


@app.post("/stock/problems/{problem_id}/review")
def stock_problem_review(request: Request, problem_id: int):
    user = need(request, *STOCK_ROLES)
    try_action(request, "Marked as reviewed",
               lambda: api(user, "inventory", "POST", f"/api/v1/inventory/problems/{problem_id}/review"))
    return back(request, "/stock")


# ---------- Stock import from a .csv or .xlsx file ----------

@app.get("/stock/import", response_class=HTMLResponse)
def import_page(request: Request):
    user = need(request, *STOCK_ROLES)
    return render(request, "import.html", {"home": "/" if user["role"] == STOCK_CLERK else "/stock"})


@app.get("/stock/import/template.csv")
def import_template(request: Request):
    """A ready-to-fill file: every item with its current quantity, reorder settings, and supplier.
    The Manager's template also has prices, and new products can be added as extra rows."""
    user = need(request, *STOCK_ROLES)
    items = api(user, "inventory", "GET", "/api/v1/inventory/items")
    suppliers = {sp["id"]: sp["name"] for sp in optional(lambda: api(user, "supplier", "GET", "/api/v1/supplier/suppliers"), [])}
    manager = user["role"] == MANAGER
    prices = {p["sku"]: p["price"] for p in api(user, "pos", "GET", "/api/v1/products", params={"all": "true"})} if manager else {}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["SKU", "Name"] + (["Price"] if manager else []) +
                    ["Quantity", "Reorder at", "Reorder qty", "Supplier", "PO number"])
    for i in items:
        price = [f"{prices[i['sku']]:.2f}" if i["sku"] in prices else ""] if manager else []
        writer.writerow([i["sku"], i["name"]] + price +
                        [i["quantity"], i["reorderThreshold"], i["reorderQuantity"], suppliers.get(i["supplierId"], ""), ""])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="stocksync-stock-template.csv"'})


def optional(fn, default):
    """Run an API call that a page can do without (e.g. the supplier list)."""
    try:
        return fn()
    except (ServiceDown, ApiFailed):
        return default


def check_import_rows(rows: list[dict], items: dict, mode: str, can_add_products: bool, suppliers: list | None):
    """Add current/new quantities to each parsed row, mark new products, and mark rows that can't be imported."""
    by_name = {sp["name"].strip().lower(): sp["id"] for sp in suppliers or []}
    by_id = {str(sp["id"]): sp["id"] for sp in suppliers or []}
    seen_skus = set()
    for r in rows:
        item = items.get(r["sku"])
        problems = [r["error"]] if r["error"] else []
        r["new"] = bool(r["sku"]) and item is None
        if r["new"]:
            if not can_add_products:
                problems.append("new SKU: only the Manager can add new products")
            elif not r["name"] or r["price"] is None:
                problems.append("new SKU: add a Name and a Price to create the product")
        if r["sku"] in seen_skus:
            problems.append("SKU appears twice in the file")
        seen_skus.add(r["sku"])
        if r["quantity"] is not None:
            if mode == "add" and r["quantity"] < 1:
                problems.append("quantity received must be at least 1")
            if mode == "set" and r["quantity"] < 0:
                problems.append("counted quantity can't be negative")
        if r["reorderThreshold"] is not None and r["reorderThreshold"] < 0:
            problems.append("reorder point can't be negative")
        if r["reorderQuantity"] is not None and r["reorderQuantity"] < 1:
            problems.append("reorder quantity must be at least 1")
        r["supplierId"] = None
        if r["supplier"]:
            if suppliers is None:
                problems.append("Supplier is unavailable, so the supplier column can't be checked")
            else:
                r["supplierId"] = by_name.get(r["supplier"].strip().lower()) or by_id.get(r["supplier"].strip())
                if r["supplierId"] is None:
                    problems.append(f'unknown supplier "{r["supplier"]}"')
        r["error"] = "; ".join(problems) or None
        if item:
            r["name"] = item["name"]  # existing items keep their name; the file's Name is only for new products
        r["current"] = item["quantity"] if item else (0 if r["new"] else None)
        if r["current"] is not None and not r["error"]:
            r["after"] = r["current"] + r["quantity"] if mode == "add" else r["quantity"]
            r["change"] = r["after"] - r["current"]
    return rows


@app.post("/stock/import/preview", response_class=HTMLResponse)
async def import_preview(request: Request, file: UploadFile = File(...), mode: str = Form("add")):
    user = need(request, *STOCK_ROLES)
    home = "/" if user["role"] == STOCK_CLERK else "/stock"
    if mode not in ("add", "set"):
        mode = "add"
    data = await file.read(importer.MAX_BYTES + 1)
    try:
        rows = importer.parse(file.filename or "", data)
    except importer.ImportFileError as exc:
        flash(request, f"Could not read {file.filename or 'the file'}: {exc}", "error")
        return go("/stock/import")
    items = {i["sku"]: i for i in await run_in_threadpool(api, user, "inventory", "GET", "/api/v1/inventory/items")}
    suppliers = None
    if any(r["supplier"] for r in rows):
        suppliers = await run_in_threadpool(optional, lambda: api(user, "supplier", "GET", "/api/v1/supplier/suppliers"), None)
    rows = check_import_rows(rows, items, mode, user["role"] == MANAGER, suppliers)
    ready = [r for r in rows if not r["error"]]
    payload = json.dumps([{k: r[k] for k in ("sku", "quantity", "reorderThreshold", "reorderQuantity", "poId",
                                              "supplierId", "new", "name", "price")} for r in ready])
    return render(request, "import_preview.html", {
        "rows": rows, "ready": ready, "new_count": sum(1 for r in ready if r["new"]), "mode": mode,
        "file_name": file.filename or "", "payload": payload, "import_id": uuid.uuid4().hex, "home": home})


@app.post("/stock/import/apply")
def import_apply(request: Request, mode: str = Form(...), file_name: str = Form(""), rows_json: str = Form(...),
                 import_id: str = Form(...)):
    user = need(request, *STOCK_ROLES)
    home = "/" if user["role"] == STOCK_CLERK else "/stock"
    try:
        rows = json.loads(rows_json)
    except ValueError:
        flash(request, "The import could not be read; upload the file again", "error")
        return go(home)
    # 1. New products are created in POS first (it owns products and prices). "Already exists" is fine:
    #    it means this import was confirmed before, or the product was added meanwhile.
    skipped, added = [], 0
    for r in [r for r in rows if r.get("new")]:
        if user["role"] != MANAGER:
            raise NotAllowed()
        try:
            api(user, "pos", "POST", "/api/v1/products", {"sku": r["sku"], "name": r["name"], "price": r["price"]})
            added += 1
        except ApiFailed as exc:
            if exc.status != 409:
                skipped.append(f"{r['sku']} ({exc.message})")
                rows.remove(r)
        except ServiceDown:
            flash(request, "POS is unavailable, so new products can't be added. Nothing was imported; try again shortly.", "error")
            return go(home)
    if not rows:
        flash(request, "Nothing was imported: " + "; ".join(skipped), "error")
        return go(home)
    # 2. Inventory applies every row in one go; new products get their stock item created there.
    body = {"mode": mode, "fileName": file_name,
            "rows": [{"sku": r["sku"], "quantity": r["quantity"], "reorderThreshold": r.get("reorderThreshold"),
                      "reorderQuantity": r.get("reorderQuantity"), "poId": r.get("poId"),
                      "supplierId": r.get("supplierId"), "create": bool(r.get("new")), "name": r.get("name")}
                     for r in rows]}
    result = try_action(request, "", lambda: api(user, "inventory", "POST", "/api/v1/inventory/imports", body,
                                                 extra_headers={"Idempotency-Key": f"import-{import_id}"}))
    if result:
        what = "received into stock" if mode == "add" else "updated from the stock count"
        created = f" {added} new product{'' if added == 1 else 's'} added." if added else ""
        flash(request, f"Imported {result['rows']} row{'' if result['rows'] == 1 else 's'} from {file_name or 'the file'}: "
                       f"{result['changed']} item{'' if result['changed'] == 1 else 's'} {what}.{created}")
    if skipped:
        flash(request, "Not added: " + "; ".join(skipped), "error")
    return go(home)


# ---------- Purchasing: purchase orders, suppliers, failed emails (Supplier; Manager only) ----------

PO_STATUSES = ["CREATED", "SENT", "CONFIRMED", "RECEIVED", "CANCELLED"]


@app.get("/purchasing", response_class=HTMLResponse)
def purchasing_page(request: Request, status: str = ""):
    user = need(request, MANAGER)
    orders = api(user, "supplier", "GET", "/api/v1/supplier/purchase-orders",
                 params={"status": status} if status else None)
    suppliers = api(user, "supplier", "GET", "/api/v1/supplier/suppliers")
    failed = api(user, "supplier", "GET", "/api/v1/emails", params={"status": "FAILED"})
    return render(request, "purchasing.html", {"orders": orders, "status": status, "statuses": PO_STATUSES,
                                               "suppliers": suppliers, "failed_emails": failed})


@app.get("/purchasing/orders/{code}", response_class=HTMLResponse)
def order_page(request: Request, code: str):
    user = need(request, MANAGER)
    order = api(user, "supplier", "GET", f"/api/v1/supplier/purchase-orders/{code}")
    return render(request, "order.html", {"order": order})


@app.post("/purchasing/orders/{code}/status")
def order_status(request: Request, code: str, status: str = Form(...)):
    user = need(request, MANAGER)
    try_action(request, f"{code} is now {status}",
               lambda: api(user, "supplier", "PATCH", f"/api/v1/supplier/purchase-orders/{code}", {"status": status}))
    return back(request, f"/purchasing/orders/{code}")


@app.post("/purchasing/orders/{code}/resend")
def order_resend(request: Request, code: str):
    user = need(request, MANAGER)
    result = try_action(request, "", lambda: api(user, "supplier", "POST",
                                                 f"/api/v1/supplier/purchase-orders/{code}/resend"))
    if result:
        flash(request, f"Email {result['status'].lower()}", "ok" if result["status"] == "SENT" else "error")
    return back(request, f"/purchasing/orders/{code}")


@app.post("/purchasing/suppliers")
def supplier_add(request: Request, name: str = Form(""), email: str = Form(""), lead_time: str = Form("3")):
    user = need(request, MANAGER)
    body = {"name": name, "email": email, "leadTimeDays": to_int(lead_time, -1), "active": True}
    try_action(request, f"Supplier {name} added",
               lambda: api(user, "supplier", "POST", "/api/v1/supplier/suppliers", body))
    return back(request, "/purchasing")


@app.post("/purchasing/suppliers/{supplier_id}")
def supplier_edit(request: Request, supplier_id: int, name: str = Form(""), email: str = Form(""),
                  lead_time: str = Form("3"), active: str = Form("")):
    user = need(request, MANAGER)
    body = {"name": name, "email": email, "leadTimeDays": to_int(lead_time, -1), "active": bool(active)}
    try_action(request, f"Supplier {name} saved",
               lambda: api(user, "supplier", "PUT", f"/api/v1/supplier/suppliers/{supplier_id}", body))
    return back(request, "/purchasing")


# ---------- Equipment: risk cards, alerts, register, emails (Equipment) ----------

DEVICE_TYPES = ["POS_TERMINAL", "RECEIPT_PRINTER", "BARCODE_SCANNER", "NETWORK_DEVICE"]
DEVICE_TYPE_LABELS = {"POS_TERMINAL": "POS terminal", "RECEIPT_PRINTER": "Receipt printer",
                      "BARCODE_SCANNER": "Barcode scanner", "NETWORK_DEVICE": "Network device"}


def equipment_context(user: dict) -> dict:
    devices = api(user, "equipment", "GET", "/api/v1/equipment/risk-summary")
    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    devices.sort(key=lambda d: (order.get(d["risk"]["level"], 3) if d["risk"] else 3, d["id"]))
    alerts = api(user, "equipment", "GET", "/api/v1/alerts")
    emails = api(user, "equipment", "GET", "/api/v1/emails")
    return {"devices": devices, "alerts": alerts[:20],
            "active_alerts": [a for a in alerts if a["status"] != "RESOLVED"],
            "emails": emails[:20], "failed_emails": [e for e in emails if e["status"] == "FAILED"],
            "types": DEVICE_TYPES}


@app.get("/equipment", response_class=HTMLResponse)
def equipment_page(request: Request):
    user = need(request, *EQUIPMENT_ROLES)
    return render(request, "equipment.html", equipment_context(user))


@app.post("/equipment/register")
def register_device(request: Request, id: str = Form(""), name: str = Form(""), type: str = Form(""),
                    serial_no: str = Form(""), location: str = Form(""), install_date: str = Form(""),
                    warranty_end: str = Form(""), expected_life_months: str = Form("60")):
    user = need(request, *EQUIPMENT_ROLES)
    body = {"id": id, "name": name, "type": type, "serialNo": serial_no, "location": location,
            "installDate": install_date or None, "warrantyEnd": warranty_end or None,
            "expectedLifeMonths": to_int(expected_life_months, 0)}
    result = try_action(request, f"Device {id} registered",
                        lambda: api(user, "equipment", "POST", "/api/v1/equipment", body))
    return go(f"/equipment/devices/{result['id']}") if result else back(request, "/equipment")


@app.get("/equipment/devices/{device_id}", response_class=HTMLResponse)
def device_page(request: Request, device_id: str):
    user = need(request, *EQUIPMENT_ROLES)
    device = api(user, "equipment", "GET", f"/api/v1/equipment/{device_id}")
    return render(request, "device.html", {"d": device, "chart": score_chart(device["scores"])})


def score_chart(scores: list[dict]) -> dict | None:
    """Points for the device's score-trend chart (oldest first), in a 1000 x 200 drawing.
    The plot ends at x=900 so the threshold labels sit to its right and never cover a point."""
    if len(scores) < 2:
        return None
    left, right, top, bottom = 36, 900, 12, 172
    rows = list(reversed(scores))
    step = (right - left) / (len(rows) - 1)
    y = lambda v: round(bottom - (bottom - top) * v / 100, 1)  # noqa: E731
    points = [{"x": round(left + i * step, 1), "y": y(r["score"]), "score": r["score"], "level": r["level"],
               "when": r["recordedAt"]} for i, r in enumerate(rows)]
    return {"points": points, "line": " ".join(f"{p['x']},{p['y']}" for p in points),
            "y40": y(40), "y70": y(70), "y0": y(0), "y100": y(100), "left": left, "right": right,
            "first": rows[0]["recordedAt"], "last": rows[-1]["recordedAt"]}


@app.post("/equipment/devices/{device_id}/maintenance")
def device_maintenance(request: Request, device_id: str, action: str = Form("")):
    user = need(request, *EQUIPMENT_ROLES)
    try_action(request, "Maintenance recorded; the alert is resolved and the history starts fresh",
               lambda: api(user, "equipment", "POST", f"/api/v1/equipment/{device_id}/maintenance-logs",
                           {"action": action}))
    return back(request, f"/equipment/devices/{device_id}")


@app.post("/equipment/alerts/{alert_id}/acknowledge")
def alert_ack(request: Request, alert_id: int):
    user = need(request, *EQUIPMENT_ROLES)
    try_action(request, f"Alert {alert_id} acknowledged",
               lambda: api(user, "equipment", "POST", f"/api/v1/alerts/{alert_id}/acknowledge"))
    return back(request, "/equipment")


@app.get("/equipment/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    user = need(request, MANAGER)
    settings = api(user, "equipment", "GET", "/api/v1/equipment/settings")
    return render(request, "settings.html", {"s": settings})


@app.post("/equipment/settings")
async def settings_save(request: Request):
    user = need(request, MANAGER)
    form = await request.form()
    thresholds, weights = [], {}
    for key, value in form.items():
        if key.startswith("healthy__"):
            metric = key[len("healthy__"):]
            thresholds.append({"metric": metric, "healthy": to_float(value, 0),
                               "critical": to_float(form.get(f"critical__{metric}"), 0)})
        elif key.startswith("weight__"):
            weights[key[len("weight__"):]] = to_float(value, -1)
    try_action(request, "Risk settings saved",
               lambda: api(user, "equipment", "PUT", "/api/v1/equipment/settings",
                           {"thresholds": thresholds, "weights": weights}))
    return go("/equipment/settings")


# ---------- Retry a failed call or resend a failed email (from any area page) ----------

RETRY_ROLES = {("pos", "calls"): [MANAGER], ("inventory", "calls"): STOCK_ROLES,
               ("supplier", "emails"): [MANAGER], ("equipment", "emails"): EQUIPMENT_ROLES}


@app.post("/retry/{service}/{kind}/{item_id}")
def retry_item(request: Request, service: str, kind: str, item_id: int):
    user = need(request)
    roles = RETRY_ROLES.get((service, kind))
    if not roles or user["role"] not in roles:
        raise NotAllowed()
    path = f"/api/v1/pending-calls/{item_id}/retry" if kind == "calls" else f"/api/v1/emails/{item_id}/resend"
    result = try_action(request, "", lambda: api(user, service, "POST", path))
    if result:
        ok = result["status"] == "SENT"
        flash(request, f"{'Retried' if kind == 'calls' else 'Resent'}: now {result['status']}", "ok" if ok else "error")
    return back(request, "/")


# ---------- Admin: users and system status (Manager) ----------

@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    user = need(request, MANAGER)
    health = service_health()
    counts = {}
    for service, path in [("pos", "/api/v1/pending-calls"), ("inventory", "/api/v1/pending-calls"),
                          ("supplier", "/api/v1/emails"), ("equipment", "/api/v1/emails")]:
        try:
            rows = api(user, service, "GET", path)
            counts[service] = {s: sum(1 for r in rows if r["status"] == s) for s in ("PENDING", "QUEUED", "SENT", "FAILED")}
        except (ServiceDown, ApiFailed):
            counts[service] = None
    with DB.session() as s:
        users = [{"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role, "active": u.active}
                 for u in s.exec(select(User).order_by(User.role, User.username)).all()]
    return render(request, "admin.html", {"health": health, "counts": counts, "users": users, "roles": ROLES})


@app.post("/admin/users")
def user_add(request: Request, username: str = Form(""), full_name: str = Form(""), role: str = Form(""),
             password: str = Form("")):
    me = need(request, MANAGER)
    username = username.strip().lower()
    if not username or not full_name.strip() or role not in ROLES or len(password) < 8:
        flash(request, "Username, full name, a role, and a password of 8+ characters are required", "error")
        return back(request, "/admin")
    with DB.session() as s:
        if s.exec(select(User).where(User.username == username)).first():
            flash(request, f"Username {username} is taken", "error")
            return back(request, "/admin")
        s.add(User(username=username, full_name=full_name.strip(), role=role, password_hash=hash_password(password)))
        s.commit()
    log_change(log, me["username"], f"user {username} added as {role}")
    flash(request, f"User {username} added")
    return back(request, "/admin")


@app.post("/admin/users/{user_id}/password")
def user_password(request: Request, user_id: int, password: str = Form("")):
    me = need(request, MANAGER)
    if len(password) < 8:
        flash(request, "Passwords must be at least 8 characters", "error")
        return back(request, "/admin")
    with DB.session() as s:
        user = s.get(User, user_id)
        if not user:
            raise ApiFailed(404, "User not found")
        user.password_hash = hash_password(password)
        s.commit()
        name = user.username
    log_change(log, me["username"], f"password reset for {name}")
    flash(request, f"Password reset for {name}")
    return back(request, "/admin")


@app.post("/admin/users/{user_id}/active")
def user_active(request: Request, user_id: int):
    me = need(request, MANAGER)
    if user_id == me["id"]:
        flash(request, "You cannot deactivate your own account", "error")
        return back(request, "/admin")
    with DB.session() as s:
        user = s.get(User, user_id)
        if not user:
            raise ApiFailed(404, "User not found")
        user.active = not user.active
        s.commit()
        name, active = user.username, user.active
    log_change(log, me["username"], f"user {name} {'activated' if active else 'deactivated'}")
    flash(request, f"User {name} {'activated' if active else 'deactivated'}")
    return back(request, "/admin")
