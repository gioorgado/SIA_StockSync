from datetime import datetime

from sqlmodel import Field, SQLModel

from common.config import now


class Supplier(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    email: str
    lead_time_days: int = 3
    active: bool = True


class PurchaseOrder(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    sku: str = Field(index=True)
    item_name: str
    quantity: int
    supplier_id: int
    status: str = "CREATED"  # CREATED, SENT, CONFIRMED, RECEIVED, CANCELLED
    triggered_by: str
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
