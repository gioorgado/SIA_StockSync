"""Read a stock file (.csv or .xlsx) into rows. Plain functions, no web or database code.

The first non-empty row is the header. Column names are matched loosely (case, spaces, and
underscores don't matter), so "SKU", "Item code", "Qty", "Quantity", "Reorder at" all work."""
import csv
import io
import os
import re

MAX_ROWS = 2000
MAX_BYTES = 2 * 1024 * 1024

COLUMNS = {
    "sku": ["sku", "itemcode", "code", "productcode", "barcode"],
    "name": ["name", "productname", "itemname", "item", "description", "product"],
    "price": ["price", "unitprice", "sellingprice", "retailprice"],
    "supplier": ["supplier", "suppliername", "supplierid", "vendor"],
    "quantity": ["quantity", "qty", "count", "counted", "stock", "onhand", "received"],
    "reorderThreshold": ["reorderat", "reorderpoint", "reorderthreshold", "threshold", "reorderlevel"],
    "reorderQuantity": ["reorderqty", "reorderquantity", "orderqty", "orderquantity"],
    "poId": ["po", "ponumber", "poid", "purchaseorder"],
}


class ImportFileError(Exception):
    """The whole file can't be used (wrong type, no header, too big...)."""


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def read_table(file_name: str, data: bytes) -> list[list[str]]:
    """All rows of the first sheet (Excel) or of the file (CSV), as text."""
    if len(data) > MAX_BYTES:
        raise ImportFileError("The file is larger than 2 MB")
    ext = os.path.splitext(file_name or "")[1].lower()
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        try:
            sheet = load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
        except Exception:
            raise ImportFileError("This Excel file could not be read")
        return [["" if v is None else _cell_text(v) for v in row] for row in sheet.iter_rows(values_only=True)]
    if ext in (".csv", ".txt"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return [row for row in csv.reader(io.StringIO(text), dialect)]
    if ext == ".xls":
        raise ImportFileError("Old .xls files aren't supported. In Excel, use Save As → .xlsx or .csv")
    raise ImportFileError("Use a .csv or .xlsx file")


def _cell_text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _whole_number(text: str):
    """'12', '12.0', ' 12 ' -> 12; '' -> None; anything else -> ValueError."""
    text = str(text).strip().replace(",", "")
    if text == "":
        return None
    number = float(text)
    if not number.is_integer():
        raise ValueError
    return int(number)


def parse(file_name: str, data: bytes) -> list[dict]:
    """Rows as dicts: line, sku, name, price, supplier, quantity, reorderThreshold, reorderQuantity, poId,
    error (None if the row is fine). Name, price, and supplier are used for new products."""
    table = [row for row in read_table(file_name, data) if any(str(c).strip() for c in row)]
    if not table:
        raise ImportFileError("The file is empty")
    header = [_key(c) for c in table[0]]
    where = {}
    for field, names in COLUMNS.items():
        for i, h in enumerate(header):
            if h in names and field not in where:
                where[field] = i
    if "sku" not in where or "quantity" not in where:
        raise ImportFileError('The first row must name the columns, with at least "SKU" and "Quantity"')
    if len(table) - 1 > MAX_ROWS:
        raise ImportFileError(f"The file has more than {MAX_ROWS} rows")
    rows = []
    for line, raw in enumerate(table[1:], start=2):
        cell = lambda field: str(raw[where[field]]).strip() if field in where and where[field] < len(raw) else ""  # noqa: E731
        row = {"line": line, "sku": cell("sku").upper(), "name": cell("name") or None, "price": None,
               "supplier": cell("supplier") or None, "quantity": None, "reorderThreshold": None,
               "reorderQuantity": None, "poId": cell("poId") or None, "error": None}
        problems = []
        if cell("price"):
            try:
                row["price"] = round(float(cell("price").replace(",", "").lstrip("$₱€£")), 2)
                if row["price"] < 0:
                    problems.append("price can't be negative")
            except ValueError:
                problems.append("price must be a number")
        if not row["sku"]:
            problems.append("no SKU")
        for field, label in (("quantity", "quantity"), ("reorderThreshold", "reorder point"),
                             ("reorderQuantity", "reorder quantity")):
            try:
                row[field] = _whole_number(cell(field))
            except ValueError:
                problems.append(f"{label} must be a whole number")
        if row["quantity"] is None and "quantity must be a whole number" not in problems:
            problems.append("no quantity")
        row["error"] = "; ".join(problems) or None
        rows.append(row)
    return rows
