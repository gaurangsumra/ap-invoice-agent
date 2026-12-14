"""Make a new dummy invoice on request, for live changes a reviewer asks for.

"What if Lumenford bills 200 instead of 150?" becomes one command. The invoice comes from one of the dummy
vendors on its .example address, so the dummy-only guardrail still holds. Anything not named is copied from
the vendor's latest open PO, so the new invoice matches unless the request changes something.
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from . import rails
from .match import _norm

BLANKABLE = {"date": "invoice_date", "total": "total", "currency": "currency", "number": "invoice_number"}


class NewInvoiceError(ValueError):
    """The request cannot be turned into a dummy invoice. The message says why, in plain words."""


def find_vendor(vendors, word):
    word = _norm(word)
    for v in vendors:
        if word and (word == _norm(v["vendor_id"]) or _norm(v["name"]).startswith(word)):
            return v
    names = ", ".join(v["name"].split()[0] for v in vendors)
    raise NewInvoiceError(f'No dummy vendor called "{word.title()}". Use one of: {names}')


def _latest_open_po(pos, vendor_id):
    mine = [p for p in pos if p["vendor_id"] == vendor_id and p["status"] == "open"]
    if not mine:
        raise NewInvoiceError("This vendor has no open PO. Name one with po PO-10xxx")
    return max(mine, key=lambda p: (p["order_date"], p["po_number"]))


def _next_number(invoices, vendor):
    """Next invoice number in the vendor's own series: LE-0944 -> LE-0945."""
    best = None
    for inv in invoices:
        num = str(inv.get("invoice_number") or "")
        if inv.get("vendor_name") == vendor["name"] and "-" in num and num.rsplit("-", 1)[1].isdigit():
            prefix, digits = num.rsplit("-", 1)
            if best is None or int(digits) > int(best[1]):
                best = (prefix, digits)
    if best is None:
        prefix = "".join(w[0] for w in vendor["name"].split()[:2]).upper()
        return f"{prefix}-1001"
    prefix, digits = best
    return f"{prefix}-{int(digits) + 1:0{len(digits)}d}"


def _decimal(text, what):
    try:
        value = Decimal(str(text).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise NewInvoiceError(f'{what} reads "{text}", which is not a number') from None
    if value <= 0:
        raise NewInvoiceError(f"{what} must be more than zero")
    return value


def make(data, client_name, as_of, vendor, po=None, no_po=False, item=None, qty=None, price=None, number=None,
         blank=()):
    """Return a new dummy invoice in the same form as the seed invoices. Nothing is saved here."""
    v = find_vendor(data["vendors"], vendor)
    pos = {p["po_number"]: p for p in data["pos"]}
    if po:
        po = po.upper()
        if po not in pos:
            raise NewInvoiceError(f"{po} is not in the PO list")
        po_rec = pos[po]
    else:
        po_rec = _latest_open_po(data["pos"], v["vendor_id"])
    line = po_rec["lines"][0]
    if item:
        found = [ln for p in data["pos"] for ln in p["lines"] if _norm(ln["sku"]) == _norm(item)]
        line = found[0] if found else {"sku": item.upper(), "description": item.upper(), "unit": "EA",
                                       "qty": 1, "unit_price": "1.00"}
    q = _decimal(qty, "Quantity") if qty is not None else Decimal(str(line["qty"]))
    if q != q.to_integral_value():
        raise NewInvoiceError("Quantity must be a whole number")
    p = _decimal(price, "Price") if price is not None else Decimal(str(line["unit_price"]))
    amount = (q * p).quantize(Decimal("0.01"))

    day = str(as_of)[:10]
    date.fromisoformat(day)
    all_invoices = data["invoices"] + data.get("later", [])
    number = number.upper() if number else _next_number(all_invoices, v)
    same_day = sum(1 for i in data["invoices"] if i.get("email", {}).get("received_at", "").startswith(day))
    received_at = f"{day}T16:{min(same_day, 59):02d}:00-08:00"  # after the morning's emails, in the order made
    ids = {i.get("message_id") for i in all_invoices}
    message_id = base = f"msg-{day}-{_norm(number).lower()}-live"
    n = 2
    while message_id in ids:
        message_id, n = f"{base}{n}", n + 1

    inv = {
        "message_id": message_id,
        "email": {"from": f"{v['name']} <{v['email']}>", "subject": f"Invoice {number} for {client_name}",
                  "received_at": received_at},
        "invoice_number": number, "vendor_name": v["name"], "invoice_date": day,
        "po_number": None if no_po else po_rec["po_number"], "bill_to": client_name, "currency": "USD",
        "bank_account": v.get("bank_account"),
        "lines": [{"sku": line["sku"], "description": line["description"], "qty": int(q), "unit": line["unit"],
                   "unit_price": f"{p:.2f}", "amount": f"{amount:.2f}"}],
        "total": f"{amount:.2f}",
        "added_live": True,
    }
    for word in blank:
        if word not in BLANKABLE:
            raise NewInvoiceError(f'Cannot leave "{word}" blank. Use one of: {", ".join(BLANKABLE)}')
        inv[BLANKABLE[word]] = ""
    rails.check_dummy_only({"vendors": [], "invoices": [inv]})
    return inv


def describe(inv):
    """One line for Slack or the terminal, saying exactly what was made."""
    ln = inv["lines"][0]
    po = inv["po_number"] or "no PO"
    blanks = [w for w, f in BLANKABLE.items() if inv.get(f) in ("", None)]
    extra = f", left blank: {', '.join(blanks)}" if blanks else ""
    return (f"Added {inv['invoice_number'] or 'an invoice'} from {inv['vendor_name']} to the test inbox: "
            f"{ln['qty']:,} x {ln['description']} at ${Decimal(ln['unit_price']):,.2f} = "
            f"${Decimal(ln['amount']):,.2f}, {po}{extra}")
