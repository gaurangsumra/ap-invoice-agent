"""Write a dummy invoice as a one-page PDF. No library needed, and the same invoice always gives the same bytes."""
from decimal import Decimal


def _esc(text):
    return str(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _money(v):
    return f"${Decimal(str(v)):,.2f}"


def invoice_lines(inv, vendor):
    """What goes on the page, as (x, y, size, bold, text). Letter size, origin bottom left."""
    out = []

    def put(x, y, text, size=10, bold=False):
        out.append((x, y, size, bold, text))

    put(50, 740, vendor["name"], 16, True)
    put(50, 722, vendor["email"].split("@", 1)[1].replace(".example", "") + " (dummy vendor)", 9)
    put(430, 740, "INVOICE", 18, True)
    y = 690
    for label, value in (("Invoice number", inv.get("invoice_number") or ""), ("Invoice date", inv.get("invoice_date") or ""),
                         ("PO number", inv.get("po_number") or ""), ("Bill to", inv.get("bill_to") or ""),
                         ("Currency", inv.get("currency") or "")):
        put(50, y, f"{label}:", 10, True)
        put(150, y, value)
        y -= 16
    y -= 14
    cols = [(50, "Item"), (130, "Description"), (330, "Qty"), (375, "Unit"), (420, "Unit price"), (500, "Amount")]
    for x, h in cols:
        put(x, y, h, 10, True)
    y -= 18
    for ln in inv.get("lines") or []:
        put(50, y, ln.get("sku", ""))
        put(130, y, ln.get("description", "")[:34])
        put(330, y, f"{ln.get('qty', ''):,}" if isinstance(ln.get("qty"), int) else str(ln.get("qty", "")))
        put(375, y, ln.get("unit", ""))
        put(420, y, _money(ln["unit_price"]) if ln.get("unit_price") not in (None, "") else "")
        put(500, y, _money(ln["amount"]) if ln.get("amount") not in (None, "") else "")
        y -= 16
    y -= 10
    put(420, y, "Total", 11, True)
    put(500, y, _money(inv["total"]) if inv.get("total") not in (None, "") else "", 11, True)
    if inv.get("bank_account"):
        put(50, y - 40, "Pay to account:", 10, True)
        put(150, y - 40, f"Dummy Bank, account {inv['bank_account']}")
    put(50, 60, "Dummy invoice for a prototype demo. Not a real company or a real bill.", 8)
    return out


def render(inv, vendor):
    """Return the PDF as bytes."""
    stream = []
    for x, y, size, bold, text in invoice_lines(inv, vendor):
        font = "F2" if bold else "F1"
        stream.append(f"BT /{font} {size} Tf {x} {y} Td ({_esc(text)}) Tj ET")
    content = "\n".join(stream).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
