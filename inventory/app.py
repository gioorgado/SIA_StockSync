"""Inventory service (port 8002): stock levels, stock history, reorder settings. API only."""
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import select

from common.config import env, env_int, iso
from common.db import Database
from common.middleware import CorrelationIdMiddleware, get_logger, log_change
from common.outbox import (PendingCall, ProcessedRequest, add_call, deliver, deliver_pending, list_calls,
                           remember, retry_call, seen, start_loop)
from common.security import MANAGER, STOCK_CLERK, ApiError, Caller, allow, api_caller, install_error_handlers
from inventory.models import StockItem, StockMovement, StockProblem

DB = Database(env("INVENTORY_DB", "data/inventory.db"),
              [StockItem, StockMovement, StockProblem, ProcessedRequest, PendingCall])
log = get_logger("inventory")
auth = api_caller({"INVENTORY_API_KEY": "pos"})
STAFF = [STOCK_CLERK, MANAGER]


def supplier_url() -> str:
    return env("SUPPLIER_URL", "http://127.0.0.1:8003")


def supplier_key() -> str:
    return env("SUPPLIER_API_KEY")


def send_now(call_ids: list[int]):
    for call_id in call_ids:
        deliver(DB, call_id, supplier_key())


def background_job():
    deliver_pending(DB, supplier_key())


@asynccontextmanager
async def lifespan(app):
    DB.create_tables()
    task = start_loop(background_job, log)
    yield
    task.cancel()


app = FastAPI(title="StockSync Inventory", lifespan=lifespan)
app.add_middleware(CorrelationIdMiddleware)
install_error_handlers(app)


@app.get("/health")
def health():
    if not DB.ok():
        return JSONResponse({"status": "down", "service": "inventory"}, status_code=503)
    return {"status": "ok", "service": "inventory"}


def item_json(i: StockItem) -> dict:
    return {"sku": i.sku, "name": i.name, "quantity": i.quantity, "available": max(0, i.quantity),
            "reorderThreshold": i.reorder_threshold, "reorderQuantity": i.reorder_quantity,
            "supplierId": i.supplier_id, "low": i.quantity <= i.reorder_threshold, "negative": i.quantity < 0}


def problem_json(p: StockProblem) -> dict:
    return {"id": p.id, "sku": p.sku, "type": p.type, "details": p.details, "status": p.status,
            "createdAt": iso(p.created_at)}


def get_item(s, sku: str) -> StockItem:
    item = s.get(StockItem, sku)
    if not item:
        raise ApiError(404, f"Item {sku} not found")
    return item


# ---------- from POS ----------

class SaleLine(BaseModel):
    sku: str
    quantity: int


class SaleEvent(BaseModel):
    saleId: str
    completedAt: str
    items: list[SaleLine]


@app.post("/api/v1/inventory/sales-events", status_code=201)
def sales_event(event: SaleEvent, tasks: BackgroundTasks, caller: Caller = Depends(auth),
                idempotency_key: str = Header(...)):
    allow(caller, services=["pos"])
    with DB.session() as s:
        saved = seen(s, idempotency_key)
        if saved is not None:
            return JSONResponse(saved, status_code=200)
        triggered, call_ids = [], []
        for line in event.items:
            item = s.get(StockItem, line.sku)
            if not item:
                s.add(StockProblem(sku=line.sku, type="UNKNOWN_SKU",
                                   details=f"Sale {event.saleId} sold {line.quantity} of an unknown SKU"))
                continue
            item.quantity -= line.quantity
            s.add(StockMovement(sku=item.sku, change=-line.quantity, reason="SALE", reference=event.saleId,
                                user=caller.name))
            if item.quantity < 0:
                s.add(StockProblem(sku=item.sku, type="NEGATIVE_STOCK",
                                   details=f"Stock is {item.quantity} after sale {event.saleId}"))
            if item.quantity <= item.reorder_threshold:
                if item.supplier_id is None:
                    open_problem = s.exec(select(StockProblem).where(
                        StockProblem.sku == item.sku, StockProblem.type == "NO_SUPPLIER",
                        StockProblem.status == "OPEN")).first()
                    if not open_problem:
                        s.add(StockProblem(sku=item.sku, type="NO_SUPPLIER",
                                           details="Stock is low but no supplier is set, so no reorder was sent"))
                    continue
                body = {"sku": item.sku, "name": item.name, "currentStock": item.quantity,
                        "reorderThreshold": item.reorder_threshold, "suggestedQuantity": item.reorder_quantity,
                        "triggeredBy": event.saleId, "supplierId": item.supplier_id}
                call = add_call(s, "POST", f"{supplier_url()}/api/v1/supplier/reorder-triggers", body,
                                f"reorder-{item.sku}-{event.saleId}")
                triggered.append(item.sku)
                call_ids.append(call.id)
        result = {"status": "applied", "saleId": event.saleId, "reorderTriggered": triggered}
        remember(s, idempotency_key, result)
        s.commit()
    log_change(log, caller.name, f"sale {event.saleId} applied, reorders: {triggered}")
    tasks.add_task(send_now, call_ids)
    return result


class ItemName(BaseModel):
    name: str


@app.put("/api/v1/inventory/items/{sku}")
def upsert_item(sku: str, data: ItemName, caller: Caller = Depends(auth), idempotency_key: str = Header(...)):
    allow(caller, services=["pos"])
    with DB.session() as s:
        saved = seen(s, idempotency_key)
        if saved is not None:
            return JSONResponse(saved, status_code=200)
        item = s.get(StockItem, sku)
        created = item is None
        if created:
            item = StockItem(sku=sku, name=data.name, quantity=0,
                             reorder_threshold=env_int("DEFAULT_REORDER_THRESHOLD", 5),
                             reorder_quantity=env_int("DEFAULT_REORDER_QUANTITY", 20))
            s.add(item)
        else:
            item.name = data.name
        s.flush()
        result = item_json(item)
        remember(s, idempotency_key, result)
        s.commit()
    log_change(log, caller.name, f"item {sku} {'created' if created else 'renamed'}: {data.name}")
    return JSONResponse(result, status_code=201 if created else 200)


# ---------- staff ----------

@app.get("/api/v1/inventory/items")
def list_items(caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        return [item_json(i) for i in s.exec(select(StockItem).order_by(StockItem.sku)).all()]


@app.get("/api/v1/inventory/items/{sku}")
def item_detail(sku: str, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        item = get_item(s, sku)
        moves = s.exec(select(StockMovement).where(StockMovement.sku == sku)
                       .order_by(StockMovement.id.desc()).limit(100)).all()
        result = item_json(item)
        result["movements"] = [{"id": m.id, "change": m.change, "reason": m.reason, "reference": m.reference,
                                "user": m.user, "createdAt": iso(m.created_at)} for m in moves]
        return result


class Policy(BaseModel):
    reorderThreshold: int
    reorderQuantity: int
    supplierId: int | None = None


@app.put("/api/v1/inventory/items/{sku}/policy")
def set_policy(sku: str, data: Policy, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    if data.reorderThreshold < 0 or data.reorderQuantity < 1:
        raise ApiError(400, "Threshold must be 0 or more and reorder quantity at least 1")
    with DB.session() as s:
        item = get_item(s, sku)
        item.reorder_threshold, item.reorder_quantity = data.reorderThreshold, data.reorderQuantity
        item.supplier_id = data.supplierId
        s.commit()
        result = item_json(item)
    log_change(log, caller.name, f"item {sku} policy: threshold {data.reorderThreshold}, "
                                 f"quantity {data.reorderQuantity}, supplier {data.supplierId}")
    return result


class Receipt(BaseModel):
    quantity: int
    poId: str | None = None


@app.post("/api/v1/inventory/items/{sku}/receipts", status_code=201)
def receive(sku: str, data: Receipt, tasks: BackgroundTasks, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    if data.quantity < 1:
        raise ApiError(400, "Quantity must be at least 1")
    po_id = (data.poId or "").strip() or None
    with DB.session() as s:
        item = get_item(s, sku)
        item.quantity += data.quantity
        move = StockMovement(sku=sku, change=data.quantity, reason="DELIVERY", reference=po_id or "delivery",
                             user=caller.name)
        s.add(move)
        s.flush()
        call = add_call(s, "POST", f"{supplier_url()}/api/v1/supplier/deliveries",
                        {"sku": sku, "quantity": data.quantity, "poId": po_id}, f"delivery-{move.id}")
        s.commit()
        result, call_id = item_json(item), call.id
    log_change(log, caller.name, f"item {sku} received {data.quantity} ({po_id or 'no PO'})")
    tasks.add_task(send_now, [call_id])
    return result


class Adjustment(BaseModel):
    change: int
    reason: str


@app.post("/api/v1/inventory/items/{sku}/adjustments", status_code=201)
def adjust(sku: str, data: Adjustment, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    if data.change == 0 or not data.reason.strip():
        raise ApiError(400, "Change must not be 0 and a reason is required")
    with DB.session() as s:
        item = get_item(s, sku)
        item.quantity += data.change
        s.add(StockMovement(sku=sku, change=data.change, reason="ADJUSTMENT", reference=data.reason.strip(),
                            user=caller.name))
        s.commit()
        result = item_json(item)
    log_change(log, caller.name, f"item {sku} adjusted {data.change:+d}: {data.reason}")
    return result


class ImportRow(BaseModel):
    sku: str
    quantity: int
    reorderThreshold: int | None = None
    reorderQuantity: int | None = None
    poId: str | None = None
    supplierId: int | None = None
    create: bool = False      # a new product the Portal has just added in POS: create its stock item
    name: str | None = None   # needed when create is true


class ImportIn(BaseModel):
    mode: str  # "add": goods received; "set": counted quantity replaces the record
    fileName: str = ""
    rows: list[ImportRow]


MAX_IMPORT_ROWS = 2000


@app.post("/api/v1/inventory/imports", status_code=201)
def import_stock(data: ImportIn, tasks: BackgroundTasks, caller: Caller = Depends(auth),
                 idempotency_key: str | None = Header(None)):
    """Apply many stock changes at once, all or nothing. A repeated Idempotency-Key returns the saved result.
    Rows marked `create` are new products already added in POS: their stock item is created here (if POS's own
    product sync hasn't created it yet), so the quantity can be applied straight away."""
    allow(caller, STAFF)
    if data.mode not in ("add", "set"):
        raise ApiError(400, 'Mode must be "add" or "set"')
    if not data.rows or len(data.rows) > MAX_IMPORT_ROWS:
        raise ApiError(400, f"An import needs 1 to {MAX_IMPORT_ROWS} rows")
    label = f"import {data.fileName}".strip()[:80]
    with DB.session() as s:
        if idempotency_key:
            saved = seen(s, idempotency_key)
            if saved is not None:
                return JSONResponse(saved, status_code=200)
        errors, skus = [], set()
        for n, row in enumerate(data.rows, start=1):
            if not s.get(StockItem, row.sku) and not (row.create and (row.name or "").strip()):
                errors.append(f"row {n}: unknown SKU {row.sku}")
            if row.sku in skus:
                errors.append(f"row {n}: {row.sku} appears twice")
            skus.add(row.sku)
            if data.mode == "add" and row.quantity < 1:
                errors.append(f"row {n}: quantity received must be at least 1")
            if data.mode == "set" and row.quantity < 0:
                errors.append(f"row {n}: counted quantity can't be negative")
            if row.reorderThreshold is not None and row.reorderThreshold < 0:
                errors.append(f"row {n}: reorder point can't be negative")
            if row.reorderQuantity is not None and row.reorderQuantity < 1:
                errors.append(f"row {n}: reorder quantity must be at least 1")
        if errors:
            more = f" (and {len(errors) - 8} more)" if len(errors) > 8 else ""
            raise ApiError(400, "Nothing was imported: " + "; ".join(errors[:8]) + more)
        results, call_ids, created = [], [], 0
        for row in data.rows:
            item = s.get(StockItem, row.sku)
            is_new = item is None
            if is_new:
                item = StockItem(sku=row.sku, name=row.name.strip(), quantity=0,
                                 reorder_threshold=env_int("DEFAULT_REORDER_THRESHOLD", 5),
                                 reorder_quantity=env_int("DEFAULT_REORDER_QUANTITY", 20))
                s.add(item)
                s.flush()
                created += 1
            before = item.quantity
            if data.mode == "add":
                item.quantity += row.quantity
                po_id = (row.poId or "").strip() or None
                move = StockMovement(sku=item.sku, change=row.quantity, reason="DELIVERY",
                                     reference=po_id or label, user=caller.name)
                s.add(move)
                s.flush()
                call_ids.append(add_call(s, "POST", f"{supplier_url()}/api/v1/supplier/deliveries",
                                         {"sku": item.sku, "quantity": row.quantity, "poId": po_id},
                                         f"delivery-{move.id}").id)
            else:
                change = row.quantity - item.quantity
                if change:
                    item.quantity = row.quantity
                    s.add(StockMovement(sku=item.sku, change=change, reason="ADJUSTMENT",
                                        reference=f"stock count ({label})", user=caller.name))
            if row.reorderThreshold is not None:
                item.reorder_threshold = row.reorderThreshold
            if row.reorderQuantity is not None:
                item.reorder_quantity = row.reorderQuantity
            if row.supplierId is not None:
                item.supplier_id = row.supplierId
            results.append({"sku": item.sku, "name": item.name, "before": before, "after": item.quantity,
                            "change": item.quantity - before, "created": is_new})
        result = {"mode": data.mode, "rows": len(results), "created": created,
                  "changed": sum(1 for r in results if r["change"]), "results": results}
        if idempotency_key:
            remember(s, idempotency_key, result)
        s.commit()
    log_change(log, caller.name, f"stock import ({data.mode}) of {len(results)} rows from {data.fileName or 'a file'}")
    tasks.add_task(send_now, call_ids)
    return result


@app.get("/api/v1/inventory/problems")
def problems(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        q = select(StockProblem).order_by(StockProblem.id.desc())
        if status:
            q = q.where(StockProblem.status == status)
        return [problem_json(p) for p in s.exec(q).all()]


@app.post("/api/v1/inventory/problems/{problem_id}/review")
def review_problem(problem_id: int, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        problem = s.get(StockProblem, problem_id)
        if not problem:
            raise ApiError(404, "Problem not found")
        problem.status = "REVIEWED"
        s.commit()
        result = problem_json(problem)
    log_change(log, caller.name, f"stock problem {problem_id} reviewed")
    return result


@app.get("/api/v1/pending-calls")
def pending_calls(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    return list_calls(DB, status)


@app.post("/api/v1/pending-calls/{call_id}/retry")
def retry(call_id: int, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    status = retry_call(DB, call_id, supplier_key())
    if status is None:
        raise ApiError(404, "Call not found")
    log_change(log, caller.name, f"retried pending call {call_id}: {status}")
    return {"id": call_id, "status": status}
