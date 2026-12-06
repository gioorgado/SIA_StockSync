"""POS service (port 8001): products, prices, and cashier sales. API only."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import BackgroundTasks, Depends, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import select

from common.config import as_utc, env, iso, now
from common.db import Database
from common.middleware import CorrelationIdMiddleware, get_logger, log_change
from common.outbox import PendingCall, add_call, deliver, deliver_pending, list_calls, retry_call
from common.security import CASHIER, MANAGER, ApiError, Caller, allow, api_caller, install_error_handlers
from pos.models import Product, Sale, SaleItem

DB = Database(env("POS_DB", "data/pos.db"), [Product, Sale, SaleItem, PendingCall])
log = get_logger("pos")
auth = api_caller({})  # only the Portal calls POS


def inventory_url() -> str:
    return env("INVENTORY_URL", "http://127.0.0.1:8002")


def inventory_key() -> str:
    return env("INVENTORY_API_KEY")


def sale_code(sale_id: int) -> str:
    return f"S-{sale_id:06d}"


def on_call_success(session, call: PendingCall, data):
    if call.url.endswith("/sales-events"):
        sale = session.get(Sale, int(call.body["saleId"][2:]))
        if sale:
            sale.synced = True


def send_now(call_id: int):
    deliver(DB, call_id, inventory_key(), on_call_success)


def background_job():
    deliver_pending(DB, inventory_key(), on_call_success)


@asynccontextmanager
async def lifespan(app):
    from common.outbox import start_loop
    DB.create_tables()
    task = start_loop(background_job, log)
    yield
    task.cancel()


app = FastAPI(title="StockSync POS", lifespan=lifespan)
app.add_middleware(CorrelationIdMiddleware)
install_error_handlers(app)


@app.get("/health")
def health():
    if not DB.ok():
        return JSONResponse({"status": "down", "service": "pos"}, status_code=503)
    return {"status": "ok", "service": "pos"}


# ---------- products ----------

def product_json(p: Product) -> dict:
    return {"sku": p.sku, "name": p.name, "price": p.price, "active": p.active}


class ProductIn(BaseModel):
    sku: str
    name: str
    price: float


class ProductUpdate(BaseModel):
    name: str
    price: float
    active: bool = True


def queue_product_sync(session, product: Product):
    stamp = product.updated_at.strftime("%Y%m%dT%H%M%S%f")
    return add_call(session, "PUT", f"{inventory_url()}/api/v1/inventory/items/{product.sku}",
                    {"name": product.name}, f"product-{product.sku}-{stamp}")


@app.get("/api/v1/products")
def list_products(all: bool = False, caller: Caller = Depends(auth)):
    allow(caller, [CASHIER, MANAGER])
    if all:
        allow(caller, [MANAGER])
    with DB.session() as s:
        q = select(Product).order_by(Product.sku)
        if not all:
            q = q.where(Product.active == True)  # noqa: E712
        return [product_json(p) for p in s.exec(q).all()]


@app.post("/api/v1/products", status_code=201)
def add_product(data: ProductIn, tasks: BackgroundTasks, caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    sku, name = data.sku.strip().upper(), data.name.strip()
    if not sku or not name or data.price < 0:
        raise ApiError(400, "SKU, name, and a price of 0 or more are required")
    with DB.session() as s:
        if s.get(Product, sku):
            raise ApiError(409, f"Product {sku} already exists")
        product = Product(sku=sku, name=name, price=round(data.price, 2))
        s.add(product)
        s.flush()
        call = queue_product_sync(s, product)
        s.commit()
        result, call_id = product_json(product), call.id
    log_change(log, caller.name, f"product {sku} added: {name} {data.price:.2f}")
    tasks.add_task(send_now, call_id)
    return result


@app.put("/api/v1/products/{sku}")
def update_product(sku: str, data: ProductUpdate, tasks: BackgroundTasks, caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    if not data.name.strip() or data.price < 0:
        raise ApiError(400, "Name and a price of 0 or more are required")
    call_id = None
    with DB.session() as s:
        product = s.get(Product, sku)
        if not product:
            raise ApiError(404, f"Product {sku} not found")
        renamed = product.name != data.name.strip()
        product.name, product.price, product.active = data.name.strip(), round(data.price, 2), data.active
        product.updated_at = now()
        if renamed:
            call_id = queue_product_sync(s, product).id
        s.commit()
        result = product_json(product)
    log_change(log, caller.name, f"product {sku} updated: {result}")
    if call_id:
        tasks.add_task(send_now, call_id)
    return result


# ---------- sales ----------

class SaleLine(BaseModel):
    sku: str
    quantity: int


class SaleIn(BaseModel):
    items: list[SaleLine]


def sale_json(s, sale: Sale) -> dict:
    items = s.exec(select(SaleItem).where(SaleItem.sale_id == sale.id).order_by(SaleItem.id)).all()
    return {"id": sale.id, "saleId": sale_code(sale.id), "cashier": sale.cashier,
            "completedAt": iso(sale.completed_at), "total": sale.total, "synced": sale.synced,
            "items": [{"sku": i.sku, "name": i.name, "quantity": i.quantity, "price": i.price,
                       "lineTotal": round(i.price * i.quantity, 2)} for i in items]}


@app.post("/api/v1/sales", status_code=201)
def create_sale(data: SaleIn, tasks: BackgroundTasks, caller: Caller = Depends(auth)):
    allow(caller, [CASHIER, MANAGER])
    if not data.items:
        raise ApiError(400, "A sale needs at least one item")
    with DB.session() as s:
        lines = []
        for line in data.items:
            if line.quantity < 1:
                raise ApiError(400, f"Quantity for {line.sku} must be at least 1")
            product = s.get(Product, line.sku)
            if not product or not product.active:
                raise ApiError(400, f"Unknown SKU {line.sku}")
            lines.append((product, line.quantity))
        total = round(sum(p.price * q for p, q in lines), 2)
        sale = Sale(cashier=caller.name, total=total)
        s.add(sale)
        s.flush()
        for product, qty in lines:
            s.add(SaleItem(sale_id=sale.id, sku=product.sku, name=product.name, quantity=qty, price=product.price))
        code = sale_code(sale.id)
        body = {"saleId": code, "completedAt": iso(sale.completed_at),
                "items": [{"sku": p.sku, "quantity": q} for p, q in lines]}
        call = add_call(s, "POST", f"{inventory_url()}/api/v1/inventory/sales-events", body, f"sale-{code}")
        s.commit()
        result, call_id = sale_json(s, sale), call.id
    log_change(log, caller.name, f"sale {code} completed, total {total:.2f}")
    tasks.add_task(send_now, call_id)  # sent after the response: checkout never waits for Inventory
    return result


@app.get("/api/v1/sales/summary")  # declared before /sales/{sale_id} so "summary" is not taken as an ID
def sales_summary(days: int = 7, caller: Caller = Depends(auth)):
    """Sales per day for the last `days` days (UTC), today's totals, and today's top sellers.
    A Cashier gets their own sales only."""
    allow(caller, [CASHIER, MANAGER])
    days = max(1, min(days, 31))
    today = now().date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, datetime.min.time(), tzinfo=timezone.utc)
    with DB.session() as s:
        q = select(Sale).where(Sale.completed_at >= start)
        waiting_q = select(Sale).where(Sale.synced == False)  # noqa: E712
        if caller.role == CASHIER:
            q = q.where(Sale.cashier == caller.name)
            waiting_q = waiting_q.where(Sale.cashier == caller.name)
        sales = s.exec(q).all()
        waiting = len(s.exec(waiting_q).all())
        per_day = {first + timedelta(days=i): {"count": 0, "total": 0.0} for i in range(days)}
        today_ids = []
        for sale in sales:
            day = as_utc(sale.completed_at).date()
            if day in per_day:
                per_day[day]["count"] += 1
                per_day[day]["total"] += sale.total
            if day == today:
                today_ids.append(sale.id)
        top = {}
        if today_ids:
            for item in s.exec(select(SaleItem).where(SaleItem.sale_id.in_(today_ids))).all():
                row = top.setdefault(item.sku, {"sku": item.sku, "name": item.name, "quantity": 0, "revenue": 0.0})
                row["quantity"] += item.quantity
                row["revenue"] += item.price * item.quantity
    top_sellers = sorted(top.values(), key=lambda r: (-r["quantity"], r["sku"]))[:5]
    for r in top_sellers:
        r["revenue"] = round(r["revenue"], 2)
    today_row = per_day[today]
    return {"days": [{"date": d.isoformat(), "count": v["count"], "total": round(v["total"], 2)} for d, v in per_day.items()],
            "today": {"count": today_row["count"], "total": round(today_row["total"], 2),
                      "items": sum(r["quantity"] for r in top.values())},
            "topSellers": top_sellers, "waiting": waiting}


@app.get("/api/v1/sales")
def list_sales(synced: bool | None = None, caller: Caller = Depends(auth)):
    allow(caller, [CASHIER, MANAGER])
    with DB.session() as s:
        q = select(Sale).order_by(Sale.id.desc())
        if caller.role == CASHIER:
            q = q.where(Sale.cashier == caller.name)
        if synced is not None:
            q = q.where(Sale.synced == synced)
        return [sale_json(s, sale) for sale in s.exec(q.limit(200)).all()]


@app.get("/api/v1/sales/{sale_id}")
def get_sale(sale_id: int, caller: Caller = Depends(auth)):
    allow(caller, [CASHIER, MANAGER])
    with DB.session() as s:
        sale = s.get(Sale, sale_id)
        if not sale or (caller.role == CASHIER and sale.cashier != caller.name):
            raise ApiError(404, "Sale not found")
        return sale_json(s, sale)


# ---------- problems (failed calls) ----------

@app.get("/api/v1/pending-calls")
def pending_calls(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    return list_calls(DB, status)


@app.post("/api/v1/pending-calls/{call_id}/retry")
def retry(call_id: int, caller: Caller = Depends(auth)):
    allow(caller, [MANAGER])
    status = retry_call(DB, call_id, inventory_key(), on_call_success)
    if status is None:
        raise ApiError(404, "Call not found")
    log_change(log, caller.name, f"retried pending call {call_id}: {status}")
    return {"id": call_id, "status": status}
