"""Stock import from .csv / .xlsx files."""
import io
import re

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

import portal.app as portal_app
from portal import importer
from tests.conftest import as_role, login
from tests.test_services import stock

CLERK = as_role("Stock Clerk", "clerk")


def xlsx_bytes(rows) -> bytes:
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------- reading files ----------

def test_reads_csv_with_loose_headers_and_semicolons():
    data = "Item code;Name;Qty;Reorder at\nsku-1001;Water;12;\nSKU-2040;Noodles;3.0;4\n".encode("utf-8-sig")
    rows = importer.parse("count.csv", data)
    assert [(r["sku"], r["quantity"], r["reorderThreshold"], r["error"]) for r in rows] == [
        ("SKU-1001", 12, None, None), ("SKU-2040", 3, 4, None)]


def test_reads_xlsx_and_flags_bad_rows():
    data = xlsx_bytes([["SKU", "Quantity", "PO number"], ["SKU-1001", 10, "PO-0001"], ["SKU-1002", "ten", None],
                       [None, 5, None], [], ["SKU-1003", 2.5, None]])
    rows = importer.parse("delivery.xlsx", data)
    assert rows[0] == {"line": 2, "sku": "SKU-1001", "name": None, "price": None, "supplier": None, "quantity": 10,
                       "reorderThreshold": None, "reorderQuantity": None, "poId": "PO-0001", "error": None}
    assert rows[1]["error"] == "quantity must be a whole number"
    assert rows[2]["error"] == "no SKU"
    assert rows[3]["error"] == "quantity must be a whole number"  # 2.5 is not a whole number
    assert len(rows) == 4  # the empty row is ignored


@pytest.mark.parametrize("name, data, message", [
    ("stock.xls", b"x", "Old .xls files"),
    ("stock.pdf", b"x", "Use a .csv or .xlsx file"),
    ("stock.csv", b"Name,Price\nWater,1\n", 'at least "SKU" and "Quantity"'),
    ("stock.csv", b"", "The file is empty"),
])
def test_rejects_unusable_files(name, data, message):
    with pytest.raises(importer.ImportFileError, match=re.escape(message)):
        importer.parse(name, data)


# ---------- Inventory endpoint ----------

def test_import_adds_received_goods_and_is_safe_to_repeat(system):
    body = {"mode": "add", "fileName": "delivery.csv",
            "rows": [{"sku": "SKU-1001", "quantity": 12}, {"sku": "SKU-2040", "quantity": 40, "reorderThreshold": 8}]}
    before = stock("SKU-1001")
    headers = {**CLERK, "Idempotency-Key": "import-abc"}
    r1 = system.inventory.post("/api/v1/inventory/imports", json=body, headers=headers)
    r2 = system.inventory.post("/api/v1/inventory/imports", json=body, headers=headers)
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert r1.json()["changed"] == 2
    assert stock("SKU-1001") == before + 12  # added once, not twice
    item = system.inventory.get("/api/v1/inventory/items/SKU-2040", headers=CLERK).json()
    assert (item["quantity"], item["reorderThreshold"]) == (46, 8)
    assert item["movements"][0]["reason"] == "DELIVERY"


def test_import_stock_count_sets_quantities(system):
    body = {"mode": "set", "fileName": "count.xlsx",
            "rows": [{"sku": "SKU-1001", "quantity": 7}, {"sku": "SKU-1002", "quantity": 20}]}
    r = system.inventory.post("/api/v1/inventory/imports", json=body, headers=CLERK)
    assert r.status_code == 201
    assert (stock("SKU-1001"), stock("SKU-1002")) == (7, 20)
    assert r.json()["changed"] == 1  # SKU-1002 already had 20
    moves = system.inventory.get("/api/v1/inventory/items/SKU-1001", headers=CLERK).json()["movements"]
    assert moves[0]["reason"] == "ADJUSTMENT" and moves[0]["reference"] == "stock count (import count.xlsx)"


def test_import_with_a_bad_row_changes_nothing(system):
    before = stock("SKU-1001")
    body = {"mode": "add", "rows": [{"sku": "SKU-1001", "quantity": 5}, {"sku": "SKU-9999", "quantity": 1}]}
    r = system.inventory.post("/api/v1/inventory/imports", json=body, headers=CLERK)
    assert r.status_code == 400 and "unknown SKU SKU-9999" in r.json()["error"]
    assert stock("SKU-1001") == before
    assert system.inventory.post("/api/v1/inventory/imports", json=body,
                                 headers=as_role("Cashier")).status_code == 403


# ---------- through the Portal ----------

def test_clerk_imports_a_file_through_the_portal(system):
    client = TestClient(portal_app.app, follow_redirects=False)
    login(client, "clerk")
    stock_page = client.get("/").text
    assert 'href="/stock/import"' in stock_page and "How the file should look" not in stock_page  # form is on its own page
    assert "How the file should look" in client.get("/stock/import").text
    template = client.get("/stock/import/template.csv")
    assert template.status_code == 200 and "SKU-2040,Instant Noodles,6,5,40" in template.text

    before = stock("SKU-1001")
    data = xlsx_bytes([["SKU", "Qty"], ["SKU-1001", 10], ["SKU-9999", 3], ["SKU-2040", 40]])
    page = client.post("/stock/import/preview", data={"mode": "add"},
                       files={"file": ("delivery.xlsx", data, "application/octet-stream")})
    assert page.status_code == 200
    assert "only the Manager can add new products" in page.text and "Import 2 rows" in page.text
    assert stock("SKU-1001") == before  # nothing changes until confirmed

    form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page.text))
    form["rows_json"] = form["rows_json"].replace("&#34;", '"').replace("&quot;", '"')
    done = client.post("/stock/import/apply", data=form)
    assert done.status_code == 303 and done.headers["location"] == "/"
    assert stock("SKU-1001") == before + 10 and stock("SKU-2040") == 46
    assert "Imported 2 rows from delivery.xlsx" in client.get("/").text

    bad = client.post("/stock/import/preview", data={"mode": "add"}, files={"file": ("old.xls", b"x", "application/vnd.ms-excel")})
    assert bad.status_code == 303
    assert "Old .xls files" in client.get("/").text


# ---------- new products ----------

def read_preview_form(html: str) -> dict:
    form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', html))
    form["rows_json"] = form["rows_json"].replace("&#34;", '"').replace("&quot;", '"').replace("&#39;", "'")
    return form


def test_reads_name_price_and_supplier_columns():
    data = b"SKU,Product name,Unit price,Qty,Supplier\nSKU-5001,Green Tea,1.60,24,Metro Beverages\nSKU-5002,Rice Crackers,abc,5,\n"
    rows = importer.parse("new.csv", data)
    assert (rows[0]["name"], rows[0]["price"], rows[0]["supplier"], rows[0]["error"]) == ("Green Tea", 1.6, "Metro Beverages", None)
    assert rows[1]["error"] == "price must be a number"


def test_manager_import_adds_new_products(system):
    client = TestClient(portal_app.app, follow_redirects=False)
    login(client, "manager")
    assert "Price" in client.get("/stock/import/template.csv").text.splitlines()[0]
    data = xlsx_bytes([["SKU", "Name", "Price", "Quantity", "Reorder at", "Supplier"],
                       ["SKU-5001", "Green Tea 500ml", 1.6, 24, 6, "Metro Beverages"],   # new, complete
                       ["SKU-5002", "Rice Crackers", None, 10, None, None],               # new, no price
                       ["SKU-5003", "Mango Juice", 2.1, 12, None, "Nobody Ltd"],          # unknown supplier
                       ["SKU-1001", "ignored name", 9.99, 6, None, None]])                # existing item
    page = client.post("/stock/import/preview", data={"mode": "add"},
                       files={"file": ("new-lines.xlsx", data, "application/octet-stream")})
    assert page.status_code == 200
    assert "1 new product" in page.text and "Import 2 rows" in page.text
    assert "add a Name and a Price" in page.text and "unknown supplier" in page.text

    form = read_preview_form(page.text)
    before_water = stock("SKU-1001")
    assert client.post("/stock/import/apply", data=form).status_code == 303
    assert client.post("/stock/import/apply", data=form).status_code == 303  # a double-click changes nothing more
    manager = as_role("Manager", "manager")
    product = [p for p in system.pos.get("/api/v1/products", headers=manager).json() if p["sku"] == "SKU-5001"]
    assert product == [{"sku": "SKU-5001", "name": "Green Tea 500ml", "price": 1.6, "active": True}]
    item = system.inventory.get("/api/v1/inventory/items/SKU-5001", headers=manager).json()
    assert (item["name"], item["quantity"], item["reorderThreshold"], item["supplierId"]) == ("Green Tea 500ml", 24, 6, 1)
    assert stock("SKU-1001") == before_water + 6
    water = [p for p in system.pos.get("/api/v1/products", headers=manager).json() if p["sku"] == "SKU-1001"][0]
    assert water["name"] == "Bottled Water 500ml" and water["price"] == 0.8  # existing products are not renamed or repriced
    page = client.get("/stock").text
    assert "1 new product added" in page


def test_inventory_creates_items_only_when_told(system):
    body = {"mode": "set", "rows": [{"sku": "SKU-6001", "quantity": 3, "create": True, "name": "Paper Towels"}]}
    r = system.inventory.post("/api/v1/inventory/imports", json=body, headers=as_role("Manager"))
    assert r.status_code == 201 and r.json()["created"] == 1
    assert stock("SKU-6001") == 3
    body["rows"][0] = {"sku": "SKU-6002", "quantity": 3, "create": True}  # no name: refused
    assert system.inventory.post("/api/v1/inventory/imports", json=body, headers=as_role("Manager")).status_code == 400
