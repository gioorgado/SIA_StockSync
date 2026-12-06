from datetime import datetime

from sqlmodel import Field, SQLModel

from common.config import now


class StockItem(SQLModel, table=True):
    sku: str = Field(primary_key=True)
    name: str
    quantity: int = 0
    reorder_threshold: int
    reorder_quantity: int
    supplier_id: int | None = None


class StockMovement(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    sku: str = Field(index=True)
    change: int
    reason: str  # SALE, DELIVERY, ADJUSTMENT
    reference: str
    created_at: datetime = Field(default_factory=now)
    user: str


class StockProblem(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    sku: str
    type: str  # NEGATIVE_STOCK, UNKNOWN_SKU, NO_SUPPLIER
    details: str
    status: str = "OPEN"  # OPEN, REVIEWED
    created_at: datetime = Field(default_factory=now)
