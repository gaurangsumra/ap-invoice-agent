"""Write each dummy invoice as a PDF in data/pdfs/. This folder is also the fallback if Gmail fails live.

    python3 data/make_pdfs.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, pdf  # noqa: E402

OUT = ROOT / "data" / "pdfs"


def main():
    d = data_io.load_seed()
    vendors = {v["name"]: v for v in d["vendors"]}
    OUT.mkdir(exist_ok=True)
    later = data_io.arrived_later(as_of="9999-12-31")
    for inv in d["invoices"] + later:
        name = inv.get("invoice_number") or inv["message_id"]
        if inv in later:
            name += f" revised {inv['email']['received_at'][:10]}"  # same number as the copy it replaces
        (OUT / f"{name}.pdf").write_bytes(pdf.render(inv, vendors[inv["vendor_name"]]))
    print(f"{len(d['invoices']) + len(later)} invoice PDFs in {OUT}")


if __name__ == "__main__":
    main()
