"""The audit log: one row for everything the agent did and every decision a person made, in the order it happened.

A person can check any invoice from its email to its entry without asking the agent. Rows are only ever added.
The agent never edits or deletes one, and a reset does not clear the log (the reset itself is logged).

    Google store   the "AP Agent audit log" Sheet, tab "Log", next to the other stand-ins in Drive
    Local files    data/run/audit_log.csv, which opens in any spreadsheet

A second tab, "Invoice status" (data/run/invoice_status.csv), has one row per invoice: its latest result, the last
decision on it, who made it and when. It is rebuilt from the log after every write, so it never says anything the
log does not. It starts from the last reset, since a reset puts every invoice back to undecided.

Writing a row never stops the agent. A row that could not be written is reported in the agent's log.
"""
import contextlib
import contextvars
import sys
from datetime import datetime

from . import settings as settings_mod
from .match import DUPLICATE, HELD, READY, REPLACED, WAITING

COLUMNS = [("time", "Time"), ("who", "Who"), ("slack_id", "Slack ID"), ("action", "Action"),
           ("invoice", "Invoice"), ("vendor", "Vendor"), ("result", "Result"), ("details", "Details"),
           ("run", "Run")]
HEADER = [h for _, h in COLUMNS]
AGENT = "AP Agent"
RESULT = {READY: "Ready to post", WAITING: "Waiting for receipt", HELD: "Held, mismatch",
          DUPLICATE: "Held, duplicate", REPLACED: "Replaced by revised copy"}
_LABEL = {code: label for _, label, codes in settings_mod.MISMATCH_TYPES for code in codes}
STATUS_TAB = "Invoice status"
STATUS_HEADER = ["Invoice", "Vendor", "Status", "Latest result", "Last checked", "Last decision", "By", "Slack ID",
                 "When", "What happened", "Run"]
RESET = "Reset the starting data"
DECISIONS = {"Sent the note": "Note sent", "Sent the email": "Email sent", "Agreed with the flag": "Flagged",
             "Didn't send the note": "Note not sent", "Marked not a problem": "Marked not a problem",
             # rows written before 2026-12-12, when the card buttons were Approve and Reject
             "Approved the suggested action": "Action approved", "Rejected the suggested action": "Action rejected",
             "Approved and posted": "Posted", "Rejected, not posted": "Rejected, not posted",
             "Approval refused": "Approval refused, still open"}
OPEN = {"Ready to post": "Waiting for approval", "Held, mismatch": "Needs a decision",
        "Held, duplicate": "Needs a decision", "Waiting for receipt": "Waiting for receipt",
        "Replaced by revised copy": "Replaced by revised copy"}
_batch = contextvars.ContextVar("audit_batch", default=None)


def now():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def run_id(at=None):
    """Ties every row of one run together, and each later click to the run whose card it was."""
    return "run " + (at or datetime.now().astimezone()).strftime("%Y-%m-%d %H:%M:%S")


def row(action, who=AGENT, slack_id="", invoice="", vendor="", result="", details="", run=""):
    return {"time": now(), "who": who or AGENT, "slack_id": slack_id or "", "action": action,
            "invoice": invoice or "", "vendor": vendor or "", "result": result or "", "details": details or "",
            "run": run or ""}


def as_cells(r, csv_file=False):
    """One row as cells. In a CSV, a cell starting with = + - or @ gets a leading ' so a spreadsheet shows it as
    text and never runs it as a formula (the Sheet is written RAW, which does the same)."""
    cells = [str(r.get(k, "") or "") for k, _ in COLUMNS]
    if csv_file:
        cells = ["'" + c if c[:1] in ("=", "+", "-", "@") else c for c in cells]
    return cells


def record(store, rows):
    """Add rows to the store's audit log, then rebuild the status tab. Never raises. Inside batch(), rows wait and
    go in one write when the batch ends, so one click is one write."""
    rows = [r for r in rows if r]
    if not rows:
        return False
    pending = _batch.get()
    if pending is not None:
        pending.append(rows)
        return True
    return _write(store, rows)


def _write(store, rows):
    try:
        store.append_audit(rows)
    except Exception as e:  # noqa: BLE001 - the audit log missing a row never stops the agent, but it is reported
        print(f"Audit log not written ({len(rows)} rows): {type(e).__name__}: {e}"[:300], file=sys.stderr)
        return False
    try:
        store.refresh_status()
    except Exception as e:  # noqa: BLE001 - the log row is in. The status tab catches up on the next write
        print(f"Invoice status not rebuilt: {type(e).__name__}: {e}"[:300], file=sys.stderr)
    return True


@contextlib.contextmanager
def batch(store_factory):
    """Hold the rows written inside, then write them together."""
    if _batch.get() is not None:  # already inside a batch: the outer one writes
        yield
        return
    pending = []
    token = _batch.set(pending)
    try:
        yield
    finally:
        _batch.reset(token)
        rows = [r for group in pending for r in group]
        if rows:
            _write(store_factory(), rows)


def status_rows(log):
    """One row per invoice, from the log rows (dicts keyed by HEADER) since the last reset, first seen first.
    Status is the last decision if there is one, else what the latest check found."""
    start = max((i + 1 for i, r in enumerate(log) if r.get("Action") == RESET), default=0)
    out = {}
    for r in log[start:]:
        inv, action = r.get("Invoice", ""), r.get("Action", "")
        if not inv:
            continue
        s = out.setdefault((inv, r.get("Vendor", "")), {h: "" for h in STATUS_HEADER})
        s["Invoice"], s["Vendor"] = inv, r.get("Vendor", "")
        if action == "Checked invoice":
            s["Latest result"], s["Last checked"], s["Run"] = r.get("Result", ""), r.get("Time", ""), r.get("Run", "")
        elif action in DECISIONS:
            s.update({"Last decision": action, "By": r.get("Who", ""), "Slack ID": r.get("Slack ID", ""),
                      "When": r.get("Time", ""), "What happened": r.get("Details", "")})
    for s in out.values():
        decided = DECISIONS.get(s["Last decision"])
        s["Status"] = decided or OPEN.get(s["Latest result"], s["Latest result"] or "Not checked yet")
    return [[s[h] for h in STATUS_HEADER] for s in out.values()]


def as_dicts(cells):
    """Log rows from the Sheet as dicts, by column order, header row skipped. The Sheets API drops trailing blank
    cells, so short rows are padded."""
    rows = [list(c) for c in cells or []]
    if rows and rows[0][:len(HEADER)] == HEADER:
        rows = rows[1:]
    return [dict(zip(HEADER, row + [""] * (len(HEADER) - len(row)))) for row in rows]


def flagged(result):
    return [_LABEL.get(f.code, f.code) for f in result.mismatches]


def money(value):
    return f"USD {value:,.2f}" if value is not None else ""


# ---------- rows for one run ----------
def invoice_row(r, run):
    parts = [f"PO {r.po_number}" if r.po_number else "No PO on the invoice"]
    if r.proposed_po:
        parts.append(f"likely PO {r.proposed_po}")
    if r.total is not None:
        parts.append(f"total {money(r.total)}")
    if r.received_at:
        parts.append(f"received {r.received_at[:16].replace('T', ' ')}")
    text = ", ".join(parts) + "."
    if r.mismatches:
        text += " Flagged: " + ", ".join(flagged(r)) + "."
        text += " " + " ".join(f"{f.what}. {f.why}" for f in r.mismatches)
    elif r.posting == READY:
        text += " All three documents agree."
    return row("Checked invoice", invoice=r.invoice_number, vendor=r.vendor_name, result=RESULT.get(r.posting, r.posting),
               details=text.strip(), run=run)


def run_rows(log_row, results, counts, run):
    """The run's own row first, then one row per invoice it checked. A stopped run has only its own row."""
    claude = log_row.get("claude") or {}
    usd = claude.get("cost_usd")
    cost = f"Claude: {claude.get('calls', 0)} calls, " + (f"USD {usd}" if usd is not None else "cost unknown")
    reads = log_row.get("reads") or {}
    if reads.get("new") or reads.get("cached"):
        cost += f", {reads.get('new', 0)} PDFs read now, {reads.get('cached', 0)} from the cache"
    period = f", {log_row['period']}" if log_row.get("period") else ""
    where = f"As of {log_row.get('as_of')}{period}, {log_row.get('store')}."
    if log_row.get("error"):
        return [row("Run stopped", result="Stopped", details=f"{where} {log_row['error']} {cost}.", run=run)]
    need = log_row["held"] + log_row["waiting"]
    text = (f"{where} {log_row['received']} received, {log_row['logged']} logged, {log_row['matched']} matched, "
            f"{need} need action.")
    if counts:
        text += (f" Entries: {counts.get('added', 0)} added, {counts.get('updated', 0)} updated, "
                 f"{counts.get('kept', 0)} left as they were.")
    key = log_row.get("answer_key") or {}
    if key.get("checked"):
        text += f" Answer key: {len(key['missed'])} missed, {len(key['false_alarms'])} false alarms."
    text += f" {cost}."
    return [row("Run finished", result="Finished", details=text, run=run)] + [invoice_row(r, run) for r in results]
