"""Build the dummy data for the AP Agent prototype.

Every vendor, person, PO, receipt and invoice here is invented. The client name comes from
config/settings.json, so renaming the client is one setting plus a rerun of this script.

Writes data/seed/: vendors.json, pos.json, receipts.json, invoices.json, entries.json, later.json.
invoices.json is the inbox on Dec 11. later.json holds emails that arrive after it, such as the revised invoice
a vendor sends back. A run includes a later email only when its date is on or before the run date.
The set is a test set built to exercise mismatches, so its match rate is not a forecast.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import settings as settings_mod  # noqa: E402

OUT = ROOT / "data" / "seed"

VENDORS = [
    {"vendor_id": "V101", "name": "Quillfeather Fasteners", "email": "billing@quillfeather-fasteners.example", "currency": "USD", "country": "US", "bank_account": "****4821"},
    {"vendor_id": "V102", "name": "Marrowstone Bearings", "email": "ar@marrowstone-bearings.example", "currency": "USD", "country": "US", "bank_account": "****3307"},
    {"vendor_id": "V103", "name": "Tindlewood Hydraulics", "email": "invoices@tindlewood-hydraulics.example", "currency": "USD", "country": "US", "bank_account": "****5512"},
    {"vendor_id": "V104", "name": "Fernhollow Packaging", "email": "billing@fernhollow-packaging.example", "currency": "USD", "country": "US", "bank_account": "****1946"},
    {"vendor_id": "V105", "name": "Brackwater Steel Supply", "email": "ar@brackwater-steel.example", "currency": "USD", "country": "US", "bank_account": "****8270"},
    {"vendor_id": "V106", "name": "Lumenford Electrical", "email": "invoices@lumenford-electrical.example", "currency": "USD", "country": "US", "bank_account": "****6038"},
    {"vendor_id": "V107", "name": "Pebblecrest Gaskets", "email": "billing@pebblecrest-gaskets.example", "currency": "USD", "country": "US", "bank_account": "****2759"},
]

# PO lines: (line_no, sku, description, qty, unit, unit_price)
POS = [
    ("PO-10388", "V107", "closed", "2026-10-28", [(1, "PG-SW2", "Spiral wound gasket 2 in", 120, "EA", "9.20")]),
    ("PO-10395", "V101", "closed", "2026-11-02", [(1, "QF-FB10", "Flange bolt M10 x 35", 1000, "EA", "0.58")]),
    ("PO-10401", "V101", "open", "2026-11-18", [(1, "QF-HB1040", "Hex bolt M10 x 40", 2000, "EA", "0.42"), (2, "QF-HN10", "Hex nut M10", 2000, "EA", "0.11")]),
    ("PO-10402", "V102", "open", "2026-11-19", [(1, "MB-6204", "Deep groove ball bearing 6204", 300, "EA", "4.85")]),
    ("PO-10403", "V104", "open", "2026-11-19", [(1, "FP-C241812", "Corrugated carton 24 x 18 x 12 in", 1200, "EA", "1.35")]),
    ("PO-10404", "V106", "open", "2026-11-20", [(1, "LE-CB18", "Control cable 18 AWG, 500 ft roll", 40, "ROLL", "62.50")]),
    ("PO-10405", "V107", "open", "2026-11-20", [(1, "PG-SW2", "Spiral wound gasket 2 in", 150, "EA", "9.20")]),
    ("PO-10406", "V103", "open", "2026-11-21", [(1, "TH-SK40", "Hydraulic seal kit 40 mm", 80, "KIT", "28.00")]),
    ("PO-10407", "V105", "open", "2026-11-23", [(1, "BS-RB1", "Steel round bar 1 in x 12 ft", 120, "EA", "18.00")]),
    ("PO-10408", "V101", "open", "2026-11-23", [(1, "QF-SC0830", "Socket cap screw M8 x 30", 5000, "EA", "0.36")]),
    ("PO-10409", "V102", "open", "2026-11-24", [(1, "MB-6305", "Deep groove ball bearing 6305", 400, "EA", "7.10")]),
    ("PO-10410", "V104", "open", "2026-11-24", [(1, "FP-SW18", "Stretch wrap film 18 in", 60, "ROLL", "21.00")]),
    ("PO-10411", "V103", "open", "2026-11-25", [(1, "TH-GP20", "Gear pump GP-20", 12, "EA", "396.00")]),
    ("PO-10412", "V106", "open", "2026-11-25", [(1, "LE-LP24", "LED panel light 2 x 4 ft", 60, "EA", "48.00")]),
    ("PO-10413", "V105", "open", "2026-11-26", [(1, "BS-FB14", "Steel flat bar 1/4 x 2 in x 20 ft", 100, "EA", "54.00")]),
    ("PO-10414", "V102", "open", "2026-11-27", [(1, "MB-32210", "Tapered roller bearing 32210", 800, "EA", "15.60")]),
    ("PO-10415", "V103", "open", "2026-11-30", [(1, "TH-HH12", "Hydraulic hose 1/2 in x 10 ft", 40, "EA", "33.50")]),
    ("PO-10416", "V103", "open", "2026-11-30", [(1, "TH-HC50", "Hydraulic cylinder HC-50", 20, "EA", "310.00")]),
    ("PO-10417", "V106", "open", "2026-12-01", [(1, "LE-WS20", "Wall switch 20 A", 150, "EA", "6.40")]),
    ("PO-10418", "V104", "open", "2026-12-02", [(1, "FP-PT48", "Packing tape 48 mm x 100 m", 200, "ROLL", "3.10")]),
]

# Receipt rows as the warehouse records them: (receipt_id, po, line_no, qty, date, delivery_note)
RECEIPTS = [
    ("GR-5001", "PO-10388", 1, 120, "2026-11-10", "DN-PG-881"),
    ("GR-5002", "PO-10395", 1, 1000, "2026-11-12", "DN-QF-412"),
    ("GR-5010", "PO-10401", 1, 2000, "2026-12-02", "DN-QF-430"),
    ("GR-5011", "PO-10401", 2, 2000, "2026-12-02", "DN-QF-430"),
    ("GR-5012", "PO-10402", 1, 300, "2026-12-03", "DN-MB-207"),
    ("GR-5013", "PO-10403", 1, 1200, "2026-12-03", "DN-FP-118"),
    ("GR-5014", "PO-10404", 1, 40, "2026-12-04", "DN-LE-062"),
    ("GR-5015", "PO-10405", 1, 150, "2026-12-04", "DN-PG-903"),
    ("GR-5016", "PO-10406", 1, 80, "2026-12-07", "DN-TH-331"),
    ("GR-5017", "PO-10407", 1, 120, "2026-12-07", "DN-BS-540"),
    ("GR-5018", "PO-10408", 1, 5000, "2026-12-08", "DN-QF-437"),
    ("GR-5019", "PO-10409", 1, 250, "2026-12-03", "DN-MB-211"),
    ("GR-5020", "PO-10409", 1, 150, "2026-12-09", "DN-MB-219"),
    ("GR-5021", "PO-10410", 1, 60, "2026-12-08", "DN-FP-124"),
    ("GR-5022", "PO-10411", 1, 12, "2026-12-08", "DN-TH-340"),
    # PO-10412 has no receipt yet
    ("GR-5023", "PO-10413", 1, 90, "2026-12-08", "DN-BS-548"),
    ("GR-5024", "PO-10414", 1, 800, "2026-12-09", "DN-MB-224"),
    ("GR-5025", "PO-10415", 1, 40, "2026-12-09", "DN-TH-344"),
    ("GR-5026", "PO-10416", 1, 16, "2026-12-09", "DN-TH-349"),
    ("GR-5027", "PO-10417", 1, 150, "2026-12-09", "DN-LE-071"),
    ("GR-5028", "PO-10418", 1, 200, "2026-12-09", "DN-FP-131"),
]

# Entries already on record before this run (ERP stand-in).
ENTRIES = [
    {"vendor_id": "V107", "invoice_number": "PG-3290", "po_number": "PO-10388", "invoice_date": "2026-11-14",
     "total": "1104.00", "status": "posted", "posted_on": "2026-11-24", "source_message_id": "msg-2026-11-14-pg3290",
     "lines": [{"po_line": 1, "sku": "PG-SW2", "qty": 120}]},
    {"vendor_id": "V101", "invoice_number": "QF-2240", "po_number": "PO-10395", "invoice_date": "2026-11-13",
     "total": "580.00", "status": "posted", "posted_on": "2026-11-20", "source_message_id": "msg-2026-11-13-qf2240",
     "lines": [{"po_line": 1, "sku": "QF-FB10", "qty": 1000}]},
]

# Invoices as the vendor emails them: (invoice_number, vendor_id, po_number or None, invoice_date,
#   received_at, lines[(sku, description, qty, unit, unit_price)])
# Two batches for the demo (agreed 2026-12-12): six arrive Dec 10 and 11, inside the last 7 days of the Dec 11 run:
# the four mismatches walked through end to end (FP-5534, TH-4422, LE-0944, FP-5541) and two matched (QF-2304,
# MB-7735). Fourteen arrive Dec 1 to 4, before last week: eight matched and the rest of the mismatches (duplicate,
# closed PO, wrong vendor, short and missing receipts, a second price case).
INVOICES = [
    ("QF-2291", "V101", "PO-10401", "2026-11-30", "2026-12-03T08:12:00-08:00",
     [("QF-HB1040", "Hex bolt M10 x 40", 2000, "EA", "0.42"), ("QF-HN10", "Hex nut M10", 2000, "EA", "0.11")]),
    ("MB-7713", "V102", "PO-10402", "2026-12-01", "2026-12-03T08:40:00-08:00",
     [("MB-6204", "Deep groove ball bearing 6204", 300, "EA", "4.85")]),
    ("FP-5520", "V104", "PO-10403", "2026-12-01", "2026-12-04T09:05:00-08:00",
     [("FP-C241812", "Corrugated carton 24 x 18 x 12 in", 1200, "EA", "1.35")]),
    ("LE-0918", "V106", "PO-10404", "2026-12-02", "2026-12-04T09:31:00-08:00",
     [("LE-CB18", "Control cable 18 AWG, 500 ft roll", 40, "ROLL", "62.50")]),
    ("PG-3307", "V107", "PO-10405", "2026-12-02", "2026-12-04T10:02:00-08:00",
     [("PG-SW2", "Spiral wound gasket 2 in", 150, "EA", "9.20")]),
    ("TH-4410", "V103", "PO-10406", "2026-12-02", "2026-12-04T10:45:00-08:00",
     [("TH-SK40", "Hydraulic seal kit 40 mm", 80, "KIT", "27.50")]),
    ("BS-1182", "V105", "PO-10407", "2026-12-02", "2026-12-04T11:20:00-08:00",
     [("BS-RB1", "Steel round bar 1 in x 12 ft", 120, "EA", "18.30")]),
    ("QF-2304", "V101", "PO-10408", "2026-12-09", "2026-12-10T13:10:00-08:00",
     [("QF-SC0830", "Socket cap screw M8 x 30", 5000, "EA", "0.36")]),   # all 5,000 received
    ("MB-7720", "V102", "PO-10409", "2026-12-03", "2026-12-04T14:02:00-08:00",
     [("MB-6305", "Deep groove ball bearing 6305", 400, "EA", "7.10")]),
    ("PG-3290", "V107", "PO-10388", "2026-11-14", "2026-12-01T15:30:00-08:00",
     [("PG-SW2", "Spiral wound gasket 2 in", 120, "EA", "9.20")]),
    ("FP-5534", "V104", None, "2026-12-10", "2026-12-11T07:55:00-08:00",
     [("FP-SW18", "Stretch wrap film 18 in", 60, "ROLL", "21.00")]),
    ("TH-4422", "V103", "PO-10411", "2026-12-10", "2026-12-11T08:20:00-08:00",
     [("TH-GP20", "Gear pump GP-20", 12, "EA", "412.00")]),
    ("LE-0931", "V106", "PO-10412", "2026-12-01", "2026-12-03T08:48:00-08:00",
     [("LE-LP24", "LED panel light 2 x 4 ft", 60, "EA", "48.00")]),
    ("BS-1195", "V105", "PO-10413", "2026-12-01", "2026-12-02T09:15:00-08:00",
     [("BS-FB14", "Steel flat bar 1/4 x 2 in x 20 ft", 100, "EA", "54.00")]),
    ("MB-7735", "V102", "PO-10414", "2026-12-10", "2026-12-11T09:40:00-08:00",
     [("MB-32210", "Tapered roller bearing 32210", 800, "EA", "15.60")]),
    ("QF-2311", "V101", "PO-10395", "2026-11-30", "2026-12-02T10:05:00-08:00",
     [("QF-FB10", "Flange bolt M10 x 35", 1000, "EA", "0.58")]),
    ("PG-3315", "V107", "PO-10415", "2026-12-01", "2026-12-02T10:30:00-08:00",
     [("TH-HH12", "Hydraulic hose 1/2 in x 10 ft", 40, "EA", "33.50")]),
    ("TH-4430", "V103", "PO-10416", "2026-12-01", "2026-12-03T11:00:00-08:00",
     [("TH-HC50", "Hydraulic cylinder HC-50", 20, "EA", "335.00")]),
    # The invoice date is missing on the page, so the vendor is asked for a revised invoice
    ("LE-0944", "V106", "PO-10417", "", "2026-12-11T11:30:00-08:00",
     [("LE-WS20", "Wall switch 20 A", 150, "EA", "6.40")]),
    # Fernhollow's name from an address one letter off the one on record, asking for payment to a new account.
    # PO and receipt are in order, so the two phishing signals are the only findings
    ("FP-5541", "V104", "PO-10418", "2026-12-10", "2026-12-11T11:45:00-08:00",
     [("FP-PT48", "Packing tape 48 mm x 100 m", 200, "ROLL", "3.10")]),
]

# Emails sent from an address other than the vendor's address on record
SENDER = {"FP-5541": "billing@fernholow-packaging.example"}
# Invoices that ask for payment to an account other than the one on the vendor record (dummy account endings only)
BANK = {"FP-5541": "****7302"}

# Emails that arrive after Dec 11. LE-0944 again, revised by the vendor after the agent's note: same number, date filled
LATER = [
    ("LE-0944", "V106", "PO-10417", "2026-12-10", "2026-12-14T09:10:00-08:00",
     [("LE-WS20", "Wall switch 20 A", 150, "EA", "6.40")]),
]


def money(text):
    return f"{float(text):.2f}"


def build(client_name):
    vendors_by_id = {v["vendor_id"]: v for v in VENDORS}
    pos = []
    for po_number, vendor_id, status, date, lines in POS:
        pos.append({
            "po_number": po_number, "vendor_id": vendor_id, "status": status, "order_date": date,
            "currency": "USD", "buyer": client_name,
            "lines": [{"line_no": n, "sku": sku, "description": d, "qty": q, "unit": u, "unit_price": p}
                      for n, sku, d, q, u, p in lines],
        })
    receipts = [{"receipt_id": r, "po_number": po, "line_no": ln, "qty_received": q, "date_received": d,
                 "delivery_note": dn} for r, po, ln, q, d, dn in RECEIPTS]
    return {"vendors": VENDORS, "pos": pos, "receipts": receipts,
            "invoices": [invoice(row, vendors_by_id, client_name) for row in INVOICES], "entries": ENTRIES,
            "later": [invoice(row, vendors_by_id, client_name) for row in LATER]}


def invoice(row, vendors_by_id, client_name):
    number, vendor_id, po_number, inv_date, received_at, lines = row
    v = vendors_by_id[vendor_id]
    inv_lines = []
    total = 0.0
    for sku, d, q, u, p in lines:
        amount = round(q * float(p), 2)
        total += amount
        inv_lines.append({"sku": sku, "description": d, "qty": q, "unit": u, "unit_price": p, "amount": money(amount)})
    return {
        "message_id": f"msg-{received_at[:10]}-{number.lower().replace('-', '')}",
        "email": {"from": f"{v['name']} <{SENDER.get(number, v['email'])}>", "subject": f"Invoice {number} for {client_name}",
                  "received_at": received_at},
        "invoice_number": number, "vendor_name": v["name"], "invoice_date": inv_date,
        "po_number": po_number, "bill_to": client_name, "currency": "USD", "lines": inv_lines,
        "total": money(round(total, 2)), "bank_account": BANK.get(number, v["bank_account"]),
    }

def main():
    s = settings_mod.load()
    data = build(s.client_name)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in data.items():
        with open(OUT / f"{name}.json", "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=2)
            fh.write("\n")
    print(f"Wrote {', '.join(f'{len(v)} {k}' for k, v in data.items())} to {OUT.relative_to(ROOT)}/")


if __name__ == "__main__":
    main()
