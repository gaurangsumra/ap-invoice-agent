"""How each stand-in Sheet is laid out, and how rows turn into records and back.

A reviewer may edit a cell live (for example, add a receipt row), so reading is forgiving: dates in
2026-12-11 or 12/11/2026 form, numbers with commas or a dollar sign, extra spaces, blank rows.
A value that cannot be read stops the run and names the tab, row and column.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


class LayoutError(ValueError):
    """A Sheet cell cannot be read. The run stops."""


# (field, header a reviewer sees, kind)
VENDORS = [("vendor_id", "Vendor ID", "text"), ("name", "Vendor name", "text"), ("email", "Email", "text"),
           ("currency", "Currency", "text"), ("country", "Country", "text"), ("bank_account", "Bank account", "text")]
PO_LINES = [("po_number", "PO number", "text"), ("vendor_id", "Vendor ID", "text"), ("status", "PO status", "text"),
            ("order_date", "Order date", "date"), ("currency", "Currency", "text"), ("buyer", "Buyer", "text"),
            ("line_no", "PO line", "int"),
            ("sku", "Item", "text"), ("description", "Description", "text"), ("qty", "Quantity ordered", "number"),
            ("unit", "Unit", "text"), ("unit_price", "Unit price", "money")]
RECEIPTS = [("receipt_id", "Receipt ID", "text"), ("po_number", "PO number", "text"), ("line_no", "PO line", "int"),
            ("qty_received", "Quantity received", "number"), ("date_received", "Date received", "date"),
            ("delivery_note", "Delivery note", "text")]
ENTRIES = [("vendor_id", "Vendor ID", "text"), ("invoice_number", "Invoice number", "text"),
           ("po_number", "PO number", "text"), ("po_source", "PO from", "text"),
           ("invoice_date", "Invoice date", "date"), ("total", "Total (USD)", "money"), ("status", "Status", "text"),
           ("posted_on", "Posted on", "date"), ("posted_by", "Posted by", "text"),
           ("match_result", "Match result", "text"), ("approver", "Approver", "text"),
           ("source_message_id", "Email ID", "text"),
           ("revision_requested_on", "Revised invoice requested", "date"),
           ("replaces_message_id", "Replaces email ID", "text")]
ENTRY_LINES = [("invoice_number", "Invoice number", "text"), ("vendor_id", "Vendor ID", "text"),
               ("po_line", "PO line", "int"), ("sku", "Item", "text"), ("qty", "Quantity invoiced", "number")]

# Workbook -> tab -> columns
# Corrections the team made in Slack (launch plan). Its own tab, never on Entries.
CORRECTIONS = [("date", "Date", "date"), ("invoice_number", "Invoice number", "text"), ("check", "Check", "text"),
               ("mismatch_type", "Mismatch type", "text"), ("suggested_action", "Suggested action", "text"),
               ("did", "What the person did", "text"), ("by", "Who", "text"), ("note", "Edited note", "text"),
               ("reason", "Why", "text"), ("draft", "Agent's draft", "text"), ("to", "Note to", "text")]

BC_SHEET = {"Vendors": VENDORS, "POs": PO_LINES, "Entries": ENTRIES, "Entry lines": ENTRY_LINES,
            "Corrections": CORRECTIONS}
RECEIPTS_SHEET = {"Receipts": RECEIPTS}


# ---------- reading cells ----------
def read_date(raw):
    text = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f'"{raw}" is not a date')


def read_number(raw):
    text = str(raw).strip().replace(",", "").replace("$", "").replace("USD", "").strip()
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError(f'"{raw}" is not a number') from None


def _cell(raw, kind):
    if raw is None or str(raw).strip() == "":
        return None
    if kind == "text":
        return str(raw).strip()
    if kind == "date":
        return read_date(raw)
    value = read_number(raw)
    if kind == "int":
        if value != value.to_integral_value():
            raise ValueError(f'"{raw}" is not a whole number')
        return int(value)
    if kind == "number":
        return int(value) if value == value.to_integral_value() else str(value)
    return f"{value:.2f}"  # money stays a string, so no float rounding


def _show(value, kind):
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    return value if isinstance(value, (int, float)) else str(value)


def to_rows(records, columns):
    """Records -> [header row, data rows...] ready for the Sheets API."""
    rows = [[h for _, h, _ in columns]]
    for r in records:
        rows.append([_show(r.get(f), k) for f, _, k in columns])
    return rows


def from_rows(rows, columns, tab):
    """[header row, data rows...] from the Sheets API -> records. Columns are found by header, in any order."""
    if not rows:
        return []
    header = [str(h).strip().lower() for h in rows[0]]
    where = {}
    for field, label, _ in columns:
        if label.lower() not in header:
            raise LayoutError(f'Tab "{tab}" has no "{label}" column. The run stopped.')
        where[field] = header.index(label.lower())
    out = []
    for n, row in enumerate(rows[1:], start=2):
        if not any(str(c).strip() for c in row):
            continue  # a blank row a reviewer left
        rec = {}
        for field, label, kind in columns:
            i = where[field]
            raw = row[i] if i < len(row) else ""
            try:
                rec[field] = _cell(raw, kind)
            except ValueError as e:
                raise LayoutError(f'Tab "{tab}", row {n}, column "{label}": {e}. The run stopped.') from None
        out.append(rec)
    return out


# ---------- POs and entries have lines, so they span two shapes ----------
def flatten_pos(pos):
    return [{**{k: v for k, v in p.items() if k != "lines"}, **ln} for p in pos for ln in p["lines"]]


def nest_pos(rows):
    pos, order = {}, []
    for r in rows:
        head = {k: r[k] for k in ("po_number", "vendor_id", "status", "order_date", "currency", "buyer")}
        if r["po_number"] not in pos:
            pos[r["po_number"]] = {**head, "lines": []}
            order.append(r["po_number"])
        pos[r["po_number"]]["lines"].append({k: r[k] for k in ("line_no", "sku", "description", "qty", "unit", "unit_price")})
    return [pos[n] for n in order]


def flatten_entry_lines(entries):
    return [{"invoice_number": e["invoice_number"], "vendor_id": e["vendor_id"], **ln}
            for e in entries for ln in e.get("lines", [])]


def nest_entries(entry_rows, line_rows):
    entries = [{**e, "lines": []} for e in entry_rows]
    index = {(e["vendor_id"], e["invoice_number"]): e for e in entries}
    for ln in line_rows:
        e = index.get((ln["vendor_id"], ln["invoice_number"]))
        if e is not None:
            e["lines"].append({"po_line": ln["po_line"], "sku": ln["sku"], "qty": ln["qty"]})
    return entries
