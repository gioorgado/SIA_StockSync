"""Load demo data. Safe to run more than once: it only adds what is missing.

This one-time setup script is the only code allowed to write straight into every app's database.
Run it before starting the apps (or while they run; SQLite handles it)."""
from datetime import date
import sys

from sqlmodel import select

from common.config import env
from equipment.app import DB as EQUIPMENT_DB, create_default_settings
from equipment.models import Device
from inventory.app import DB as INVENTORY_DB
from inventory.models import StockItem
from portal.app import DB as PORTAL_DB
from portal.models import User, hash_password
from pos.app import DB as POS_DB
from pos.models import Product
from supplier.app import DB as SUPPLIER_DB
from supplier.models import Supplier

SUPPLIERS = [
    (1, "Metro Beverages", "orders@metrobev.test", 2),
    (2, "Golden Grocers Wholesale", "orders@goldengrocers.test", 4),
]

# sku, name, price, quantity, reorder threshold, reorder quantity, supplier id
PRODUCTS = [
    ("SKU-1001", "Bottled Water 500ml", 0.80, 48, 12, 48, 1),
    ("SKU-1002", "Orange Juice 1L", 2.50, 20, 6, 24, 1),
    ("SKU-1003", "Cola Can 330ml", 1.00, 36, 12, 48, 1),
    ("SKU-2040", "Instant Noodles", 1.20, 6, 5, 40, 2),
    ("SKU-2041", "White Rice 1kg", 2.20, 25, 8, 30, 2),
    ("SKU-2042", "Canned Tuna", 1.80, 30, 10, 36, 2),
    ("SKU-3001", "Potato Chips", 1.50, 28, 8, 30, 2),
    ("SKU-3002", "Chocolate Bar", 1.10, 40, 10, 40, 2),
    ("SKU-4001", "Dish Soap", 2.30, 15, 5, 20, 2),
    ("SKU-4002", "Toilet Paper 4-pack", 3.40, 18, 6, 24, 2),
]

DEVICES = [
    Device(id="EQ-POS-01", name="Front counter terminal", type="POS_TERMINAL", serial_no="PT-1001-A",
           location="Counter 1", install_date=date(2024, 6, 1), warranty_end=date(2027, 6, 1),
           expected_life_months=60),
    Device(id="EQ-POS-02", name="Back counter terminal", type="POS_TERMINAL", serial_no="PT-1002-B",
           location="Counter 2", install_date=date(2022, 6, 1), warranty_end=date(2025, 6, 1),  # out of warranty
           expected_life_months=72),
    Device(id="EQ-PRN-01", name="Counter 1 receipt printer", type="RECEIPT_PRINTER", serial_no="RP-2001-A",
           location="Counter 1", install_date=date(2024, 1, 15), warranty_end=date(2027, 1, 15),
           expected_life_months=48),
]

USERS = [
    ("manager", "Store Manager", "Manager", "SEED_MANAGER_PASSWORD"),
    ("cashier", "Front Cashier", "Cashier", "SEED_CASHIER_PASSWORD"),
    ("clerk", "Stock Clerk", "Stock Clerk", "SEED_CLERK_PASSWORD"),
    ("technician", "Maintenance Technician", "Technician", "SEED_TECHNICIAN_PASSWORD"),
]


def main():
    missing = [key for *_, key in USERS if not env(key)]
    if missing:
        sys.exit(f"Set these in .env first: {', '.join(missing)}")
    added = []
    for db in (PORTAL_DB, POS_DB, INVENTORY_DB, SUPPLIER_DB, EQUIPMENT_DB):
        db.create_tables()
    create_default_settings()

    with PORTAL_DB.session() as s:
        for username, full_name, role, key in USERS:
            if not s.exec(select(User).where(User.username == username)).first():
                s.add(User(username=username, full_name=full_name, role=role, password_hash=hash_password(env(key))))
                added.append(f"user {username}")
        s.commit()

    with SUPPLIER_DB.session() as s:
        for sid, name, email, lead in SUPPLIERS:
            if not s.get(Supplier, sid):
                s.add(Supplier(id=sid, name=name, email=email, lead_time_days=lead))
                added.append(f"supplier {name}")
        s.commit()

    with POS_DB.session() as pos, INVENTORY_DB.session() as inv:
        for sku, name, price, qty, threshold, reorder_qty, supplier_id in PRODUCTS:
            if not pos.get(Product, sku):
                pos.add(Product(sku=sku, name=name, price=price))
                added.append(f"product {sku}")
            if not inv.get(StockItem, sku):
                inv.add(StockItem(sku=sku, name=name, quantity=qty, reorder_threshold=threshold,
                                  reorder_quantity=reorder_qty, supplier_id=supplier_id))
                added.append(f"stock {sku}")
        pos.commit()
        inv.commit()

    with EQUIPMENT_DB.session() as s:
        for device in DEVICES:
            if not s.get(Device, device.id):
                s.add(Device(**device.model_dump()))
                added.append(f"device {device.id}")
        s.commit()

    print(f"Seed done. Added {len(added)} record(s)." + ("" if added else " Everything was already there."))
    for line in added:
        print("  +", line)


if __name__ == "__main__":
    main()
