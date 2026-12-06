"""Supplier service (port 8003): suppliers, purchase orders, supplier emails. API only."""
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import BackgroundTasks, Depends, FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import select

from common.config import env, iso, now
from common.db import Database
from common.middleware import CorrelationIdMiddleware, get_logger, log_change
from common.outbox import (EmailLog, ProcessedRequest, list_emails, queue_email, remember, resend_email, seen,
                           send_email_now, send_queued, start_loop)
from common.security import (MANAGER, STOCK_CLERK, ApiError, Caller, allow, api_caller,
                             install_error_handlers)
from supplier.models import PurchaseOrder, Supplier

DB = Database(env("SUPPLIER_DB", "data/supplier.db"), [Supplier, PurchaseOrder, ProcessedRequest, EmailLog])
log = get_logger("supplier")
auth = api_caller({"SUPPLIER_API_KEY": "inventory"})
STAFF = [MANAGER]
OPEN = ["CREATED", "SENT", "CONFIRMED"]
ALLOWED_CHANGES = {"SENT": ["CONFIRMED", "CANCELLED"], "CONFIRMED": ["RECEIVED", "CANCELLED"],
                   "CREATED": ["CANCELLED"]}


def po_code(po_id: int) -> str:
    return f"PO-{po_id:04d}"


def po_number(code: str) -> int:
    try:
        return int(code.upper().replace("PO-", ""))
    except ValueError:
        raise ApiError(404, f"Purchase order {code} not found")


def on_email_sent(session, email: EmailLog):
    if email.po_id:
        po = session.get(PurchaseOrder, email.po_id)
        if po and po.status == "CREATED":
            po.status = "SENT"
            po.updated_at = now()


def send_now(email_id: int):
    send_email_now(DB, email_id, on_email_sent)


def background_job():
    send_queued(DB, on_email_sent)


@asynccontextmanager
async def lifespan(app):
    DB.create_tables()
    task = start_loop(background_job, log)
    yield
    task.cancel()


app = FastAPI(title="StockSync Supplier", lifespan=lifespan)
app.add_middleware(CorrelationIdMiddleware)
install_error_handlers(app)


@app.get("/health")
def health():
    if not DB.ok():
        return JSONResponse({"status": "down", "service": "supplier"}, status_code=503)
    return {"status": "ok", "service": "supplier"}


def po_json(po: PurchaseOrder, supplier: Supplier | None = None) -> dict:
    return {"id": po.id, "poId": po_code(po.id), "sku": po.sku, "itemName": po.item_name, "quantity": po.quantity,
            "supplierId": po.supplier_id, "supplierName": supplier.name if supplier else None,
            "status": po.status, "triggeredBy": po.triggered_by, "createdAt": iso(po.created_at),
            "updatedAt": iso(po.updated_at), "allowedChanges": ALLOWED_CHANGES.get(po.status, [])}


def supplier_json(sp: Supplier) -> dict:
    return {"id": sp.id, "name": sp.name, "email": sp.email, "leadTimeDays": sp.lead_time_days, "active": sp.active}


def po_email(po: PurchaseOrder, supplier: Supplier) -> tuple[str, str]:
    today = now().date()
    subject = f"Purchase Order {po_code(po.id)} – {po.sku}"
    body = (f"Dear {supplier.name},\n\n"
            f"{env('STORE_NAME', 'Our store')} would like to order the following:\n\n"
            f"PO number:               {po_code(po.id)}\n"
            f"Date:                    {today.isoformat()}\n"
            f"SKU:                     {po.sku}\n"
            f"Item:                    {po.item_name}\n"
            f"Quantity:                {po.quantity}\n"
            f"Requested delivery date: {(today + timedelta(days=supplier.lead_time_days)).isoformat()}\n\n"
            f"Please confirm this order by replying to {env('STORE_CONTACT_EMAIL', 'the store')}.\n\n"
            f"Thank you,\n{env('STORE_NAME', 'Our store')}\n")
    return subject, body


# ---------- from Inventory ----------

class ReorderTrigger(BaseModel):
    sku: str
    name: str = ""
    currentStock: int
    reorderThreshold: int
    suggestedQuantity: int
    triggeredBy: str
    supplierId: int


@app.post("/api/v1/supplier/reorder-triggers", status_code=201)
def reorder_trigger(data: ReorderTrigger, tasks: BackgroundTasks, caller: Caller = Depends(auth),
                    idempotency_key: str = Header(...)):
    allow(caller, services=["inventory"])
    with DB.session() as s:
        saved = seen(s, idempotency_key)
        if saved is not None:
            return JSONResponse(saved, status_code=200)
        open_po = s.exec(select(PurchaseOrder).where(PurchaseOrder.sku == data.sku,
                                                     PurchaseOrder.status.in_(OPEN))).first()
        if open_po:
            result = {"poId": po_code(open_po.id), "status": open_po.status, "notification": "NONE",
                      "note": "An open purchase order already exists for this item"}
            remember(s, idempotency_key, result)
            s.commit()
            return JSONResponse(result, status_code=200)
        supplier = s.get(Supplier, data.supplierId)
        if not supplier or not supplier.active:
            raise ApiError(400, f"Unknown or inactive supplier {data.supplierId}")
        if data.suggestedQuantity < 1:
            raise ApiError(400, "Suggested quantity must be at least 1")
        po = PurchaseOrder(sku=data.sku, item_name=data.name or data.sku, quantity=data.suggestedQuantity,
                           supplier_id=supplier.id, triggered_by=data.triggeredBy)
        s.add(po)
        s.flush()
        subject, body = po_email(po, supplier)
        email = queue_email(s, supplier.email, subject, body, po_id=po.id)
        result = {"poId": po_code(po.id), "status": "CREATED", "notification": "QUEUED"}
        remember(s, idempotency_key, result)
        s.commit()
        email_id = email.id
    log_change(log, caller.name, f"{result['poId']} created for {data.sku} x{data.suggestedQuantity}")
    tasks.add_task(send_now, email_id)
    return result


class Delivery(BaseModel):
    sku: str
    quantity: int
    poId: str | None = None


@app.post("/api/v1/supplier/deliveries")
def delivery(data: Delivery, caller: Caller = Depends(auth), idempotency_key: str = Header(...)):
    allow(caller, services=["inventory"])
    with DB.session() as s:
        saved = seen(s, idempotency_key)
        if saved is not None:
            return JSONResponse(saved, status_code=200)
        if data.poId:
            po = s.get(PurchaseOrder, po_number(data.poId))
            if not po:
                raise ApiError(404, f"Purchase order {data.poId} not found")
            if po.sku != data.sku:
                raise ApiError(409, f"{data.poId} is for {po.sku}, not {data.sku}")
            if po.status not in OPEN:
                raise ApiError(409, f"{data.poId} is already {po.status}")
        else:
            po = s.exec(select(PurchaseOrder).where(PurchaseOrder.sku == data.sku,
                                                    PurchaseOrder.status.in_(OPEN))).first()
        if not po:
            result = {"status": "no open order"}
        else:
            po.status, po.updated_at = "RECEIVED", now()
            result = {"status": "received", "poId": po_code(po.id)}
        remember(s, idempotency_key, result)
        s.commit()
    log_change(log, caller.name, f"delivery of {data.sku} x{data.quantity}: {result}")
    return result


# ---------- staff ----------

@app.get("/api/v1/supplier/purchase-orders")
def list_pos(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        suppliers = {sp.id: sp for sp in s.exec(select(Supplier)).all()}
        q = select(PurchaseOrder).order_by(PurchaseOrder.id.desc())
        if status:
            q = q.where(PurchaseOrder.status == status)
        return [po_json(po, suppliers.get(po.supplier_id)) for po in s.exec(q).all()]


@app.get("/api/v1/supplier/purchase-orders/{code}")
def get_po(code: str, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        po = s.get(PurchaseOrder, po_number(code))
        if not po:
            raise ApiError(404, f"Purchase order {code} not found")
        result = po_json(po, s.get(Supplier, po.supplier_id))
    result["emails"] = list_emails(DB, po_id=result["id"])
    return result


class StatusChange(BaseModel):
    status: str


@app.patch("/api/v1/supplier/purchase-orders/{code}")
def change_status(code: str, data: StatusChange, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        po = s.get(PurchaseOrder, po_number(code))
        if not po:
            raise ApiError(404, f"Purchase order {code} not found")
        if data.status not in ALLOWED_CHANGES.get(po.status, []):
            raise ApiError(409, f"Cannot change {po_code(po.id)} from {po.status} to {data.status}")
        old = po.status
        po.status, po.updated_at = data.status, now()
        s.commit()
        result = po_json(po, s.get(Supplier, po.supplier_id))
    log_change(log, caller.name, f"{result['poId']} {old} -> {data.status}")
    return result


@app.post("/api/v1/supplier/purchase-orders/{code}/resend")
def resend_po_email(code: str, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    with DB.session() as s:
        po = s.get(PurchaseOrder, po_number(code))
        if not po:
            raise ApiError(404, f"Purchase order {code} not found")
        email = s.exec(select(EmailLog).where(EmailLog.po_id == po.id, EmailLog.status == "FAILED")
                       .order_by(EmailLog.id.desc())).first()
        if not email:
            raise ApiError(409, "There is no failed email to resend for this order")
        email_id = email.id
    status = resend_email(DB, email_id, on_email_sent)
    log_change(log, caller.name, f"resent email {email_id} for {code}: {status}")
    return {"emailId": email_id, "status": status}


class SupplierIn(BaseModel):
    name: str
    email: str
    leadTimeDays: int = 3
    active: bool = True


def check_supplier(data: SupplierIn):
    if not data.name.strip() or "@" not in data.email or data.leadTimeDays < 0:
        raise ApiError(400, "Name, a valid email, and a lead time of 0 or more days are required")


@app.get("/api/v1/supplier/suppliers")
def list_suppliers(caller: Caller = Depends(auth)):
    allow(caller, STAFF + [STOCK_CLERK])
    with DB.session() as s:
        return [supplier_json(sp) for sp in s.exec(select(Supplier).order_by(Supplier.id)).all()]


@app.post("/api/v1/supplier/suppliers", status_code=201)
def add_supplier(data: SupplierIn, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    check_supplier(data)
    with DB.session() as s:
        sp = Supplier(name=data.name.strip(), email=data.email.strip(), lead_time_days=data.leadTimeDays,
                      active=data.active)
        s.add(sp)
        s.commit()
        result = supplier_json(sp)
    log_change(log, caller.name, f"supplier added: {result}")
    return result


@app.put("/api/v1/supplier/suppliers/{supplier_id}")
def update_supplier(supplier_id: int, data: SupplierIn, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    check_supplier(data)
    with DB.session() as s:
        sp = s.get(Supplier, supplier_id)
        if not sp:
            raise ApiError(404, "Supplier not found")
        sp.name, sp.email, sp.lead_time_days, sp.active = (data.name.strip(), data.email.strip(),
                                                            data.leadTimeDays, data.active)
        s.commit()
        result = supplier_json(sp)
    log_change(log, caller.name, f"supplier updated: {result}")
    return result


@app.get("/api/v1/emails")
def emails(status: str | None = None, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    return list_emails(DB, status)


@app.post("/api/v1/emails/{email_id}/resend")
def resend(email_id: int, caller: Caller = Depends(auth)):
    allow(caller, STAFF)
    status = resend_email(DB, email_id, on_email_sent)
    if status is None:
        raise ApiError(404, "Email not found")
    log_change(log, caller.name, f"resent email {email_id}: {status}")
    return {"id": email_id, "status": status}
