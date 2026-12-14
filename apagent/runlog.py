"""The run log the dashboard reads: one row per run, and one per chat answer, with what Claude cost.

A run row has the run's own counts, whether it stopped with an error, the Claude calls it made, and how it
scored against the answer key (data/answer_key.json). Nothing here changes what the agent does.
A reset clears the log, the same as the corrections.
"""
import json
import threading
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from . import settings as settings_mod
from .match import HELD, DUPLICATE, READY, REPLACED, WAITING

ANSWER_KEY = Path(__file__).resolve().parent.parent / "data" / "answer_key.json"
_lock = threading.Lock()
_TYPE_OF = {code: key for key, _, codes in settings_mod.MISMATCH_TYPES for code in codes}
_LABEL = {key: label for key, label, _ in settings_mod.MISMATCH_TYPES}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def append(store, row):
    with _lock:
        rows = store.load_runs()
        rows.append(row)
        store.save_runs(rows)


def load_key(path=ANSWER_KEY):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {(e["invoice_number"], e["received"]): e for e in data["emails"]}


def flagged_types(result):
    return sorted({_TYPE_OF[f.code] for f in result.findings if f.mismatch and f.code in _TYPE_OF})


def score(results, key):
    """Each invoice email against the answer key. A missed mismatch is one the key flags and the run did not.
    A false alarm is one the run flagged and the key does not allow. Emails not in the key (a dummy invoice
    added live) and earlier copies a revised invoice replaced are counted, not scored."""
    out = {"checked": 0, "expected": 0, "caught": 0, "missed": [], "false_alarms": [], "not_in_key": [], "replaced": 0,
           "emails": []}
    for r in results:
        if r.posting == REPLACED:
            out["replaced"] += 1
            continue
        k = key.get((r.invoice_number, (r.received_at or "")[:10]))
        if k is None:
            out["not_in_key"].append(r.invoice_number)
            continue
        got = set(flagged_types(r))
        want, allowed = set(k["flag"]), set(k.get("flag", [])) | set(k.get("may_flag", []))
        missed, extra = sorted(want - got), sorted(got - allowed)
        out["checked"] += 1
        out["expected"] += len(want)
        out["caught"] += len(want & got)
        out["missed"] += [{"invoice_number": r.invoice_number, "type": _LABEL[t]} for t in missed]
        out["false_alarms"] += [{"invoice_number": r.invoice_number, "type": _LABEL[t]} for t in extra]
        out["emails"].append({"invoice_number": r.invoice_number, "received": (r.received_at or "")[:10],
                              "expected": [_LABEL[t] for t in sorted(want)], "flagged": [_LABEL[t] for t in sorted(got)],
                              "ok": not missed and not extra})
    return out


def reads(meter):
    """PDF reads in the run: new ones (paid now) and cached ones (free now). first_read_usd adds what every PDF
    in the run cost the one time it was read, so cost per case holds on a rerun too. None if any is unknown."""
    new = [c for c in meter.calls if c["kind"] == "read"]
    first = new + list(meter.cached)
    usd = Decimal(0)
    for c in first:
        if c is None or c.get("cost_usd") is None:
            usd = None
            break
        usd += Decimal(c["cost_usd"])
    return {"new": len(new), "cached": len(meter.cached),
            "first_read_usd": None if usd is None else str(usd.quantize(Decimal("0.000001")))}


FLAGS_FAKE_OR_DUPLICATE = {"DUPLICATE", "SENDER_NOT_ON_RECORD", "BANK_DETAILS_CHANGED"}


def fake_or_duplicate_posted(results, entries):
    """Invoices flagged Duplicate invoice, Sender not on record or Bank details changed that still have a posted
    entry from the same email. Counted from the run, so a posting a rule missed would show here."""
    posted = {e.get("source_message_id") for e in entries or [] if e.get("status") == "posted"}
    return sum(1 for r in results if r.codes & FLAGS_FAKE_OR_DUPLICATE and r.message_id in posted)


def run_row(store, as_of, started, meter, results=None, received=0, error=None, key=None, entries=None):
    row = {"kind": "run", "at": now(), "as_of": as_of, "store": store.name,
           "seconds": round(time.monotonic() - started, 1), "error": error,
           "claude": meter.total(), "reads": reads(meter)}
    if results is not None:
        row.update({
            "received": received, "logged": len(results),
            "matched": sum(r.posting == READY for r in results),
            "held": sum(r.posting in (HELD, DUPLICATE) for r in results),
            "waiting": sum(r.posting == WAITING for r in results),
            "replaced": sum(r.posting == REPLACED for r in results),
            # the launch plan, "Duplicate or fake invoice posted": the ones caught and held this run
            "duplicate_or_fake_held": sum(bool(r.codes & FLAGS_FAKE_OR_DUPLICATE) for r in results),
            "duplicate_or_fake_posted": fake_or_duplicate_posted(results, entries),
            "answer_key": score(results, key if key is not None else load_key()),
        })
    return row


def chat_row(meter):
    return {"kind": "chat", "at": now(), "claude": meter.total()}
