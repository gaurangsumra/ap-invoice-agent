"""Which invoices a run covers, by the date each email arrived (agreed 2026-12-12 for the demo).

    "recent"   the last 7 days up to the run date: "reconcile last week's invoices"
    "older"    everything that arrived before that: "now go beyond last week"
    None       every invoice in the inbox up to the run date (plain /ap-run)

A run over one period leaves the other period's entries and Slack cards as they are.
"""
from datetime import date, timedelta

RECENT_DAYS = 7
RECENT, OLDER = "recent", "older"
WORDS = {
    RECENT: ["last week", "last 7 days", "last seven days", "past week", "this week", "recent"],
    OLDER: ["before last week", "beyond last week", "older than a week", "older", "earlier"],
}


def start(as_of):
    """The first day of the recent period."""
    return date.fromisoformat(str(as_of)[:10]) - timedelta(days=RECENT_DAYS - 1)


def received_on(inv):
    return (inv.get("email") or {}).get("received_at", "")[:10]


def select(invoices, as_of, period):
    """The invoices a run covers. One that arrives after the run date has not arrived yet."""
    end = str(as_of)[:10]
    invoices = [i for i in invoices if not received_on(i) or received_on(i) <= end]
    if period is None:
        return list(invoices)
    first = start(as_of).isoformat()
    if period == RECENT:
        return [i for i in invoices if received_on(i) >= first]
    if period == OLDER:
        return [i for i in invoices if received_on(i) < first]
    raise ValueError(f"Unknown period {period!r}")


def _day(d):
    return f"{d.strftime('%b')} {d.day}"


def label(as_of, period):
    """How the period reads in Slack, the run log and the audit log. "" for a plain run."""
    if period is None:
        return ""
    first, end = start(as_of), date.fromisoformat(str(as_of)[:10])
    if period == RECENT:
        return f"last 7 days, {_day(first)} to {_day(end)}"
    return f"received before {_day(first)}"


def scope(as_of, period):
    """The run's scope as the summary says it."""
    return label(as_of, period) or f"every invoice received by {_day(date.fromisoformat(str(as_of)[:10]))}"


def find(text):
    """The period named in a command, and the text without it. Longer phrases are matched first."""
    low = f" {' '.join((text or '').lower().split())} "
    for period, phrase in sorted(((p, w) for p, ws in WORDS.items() for w in ws), key=lambda x: -len(x[1])):
        if f" {phrase} " in low:
            rest = low.replace(f" {phrase} ", " ").strip()
            return period, rest
    return None, (text or "").strip()
