"""Read the seed data. In step 2 these come from the Google Sheets stand-ins instead.

invoices.json is the inbox on Dec 11. later.json holds emails that arrive afterwards (the revised invoice a vendor
sends back). Pass the run date to include the later emails received by then.
"""
import json
from pathlib import Path

SEED = Path(__file__).resolve().parent.parent / "data" / "seed"
FILES = ("vendors", "pos", "receipts", "invoices", "entries")


def load_seed(folder=SEED, as_of=None):
    out = {}
    for name in FILES:
        with open(Path(folder) / f"{name}.json", encoding="utf-8") as fh:
            out[name] = json.load(fh)
    if as_of is not None:
        out["invoices"] = out["invoices"] + arrived_later(folder, as_of)
    return out


def arrived_later(folder=SEED, as_of=None):
    """Emails from later.json received on or before the run date."""
    path = Path(folder) / "later.json"
    if as_of is None or not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        later = json.load(fh)
    return [i for i in later if i.get("email", {}).get("received_at", "")[:10] <= str(as_of)[:10]]
