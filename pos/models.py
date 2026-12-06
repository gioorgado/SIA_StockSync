from datetime import datetime

from sqlmodel import Field, SQLModel

from common.config import now


class Product(SQLModel, table=True):
    sku: str = Field(primary_key=True)
    name: str
    price: float
    active: bool = True
    updated_at: datetime = Field(default_factory=now)


class Sale(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    cashier: str
    completed_at: datetime = Field(default_factory=now)
    total: float
    synced: bool = False


class SaleItem(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    sale_id: int = Field(index=True)
    sku: str
    name: str
    quantity: int
    price: float
