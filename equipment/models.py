from datetime import date, datetime

from sqlalchemy import Column, JSON, String
from sqlmodel import Field, SQLModel

from common.config import now


class Device(SQLModel, table=True):
    id: str = Field(primary_key=True)  # e.g. EQ-POS-02
    name: str
    type: str  # POS_TERMINAL, RECEIPT_PRINTER, BARCODE_SCANNER, NETWORK_DEVICE
    serial_no: str = Field(unique=True)
    location: str
    install_date: date
    warranty_end: date | None = None
    expected_life_months: int = 60
    status: str = "ACTIVE"
    baseline_at: datetime | None = None


class Reading(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    device_id: str = Field(index=True)
    recorded_at: datetime
    metrics: dict = Field(sa_column=Column(JSON))
    idempotency_key: str = Field(unique=True)


class RiskScore(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    device_id: str = Field(index=True)
    reading_id: int
    score: float
    level: str
    factors: dict = Field(sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=now)


class Alert(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    device_id: str = Field(index=True)
    score: float
    status: str = "OPEN"  # OPEN, NOTIFIED, ACKNOWLEDGED, RESOLVED
    created_at: datetime = Field(default_factory=now)
    last_emailed_at: datetime | None = None
    last_emailed_score: float | None = None
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None


class MaintenanceLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    device_id: str = Field(index=True)
    action: str
    # who did it; the column keeps its old name so existing databases still work
    performed_by: str = Field(sa_column=Column("technician", String, nullable=False))
    performed_at: datetime = Field(default_factory=now)
    alert_id: int | None = None


class Threshold(SQLModel, table=True):
    metric: str = Field(primary_key=True)
    category: str
    healthy: float
    critical: float


class CategoryWeight(SQLModel, table=True):
    category: str = Field(primary_key=True)
    weight: float


class SettingsChange(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    what: str
    old_value: str
    new_value: str
    changed_by: str
    changed_at: datetime = Field(default_factory=now)
