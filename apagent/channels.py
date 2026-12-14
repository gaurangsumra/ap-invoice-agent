"""Quiet channel check (launch plan): the agent alerts the AP team when a channel sends no
invoices for a day, since a broken connection or an expired credential looks the same as a quiet day.

Each run looks at the last working day before the run date. A channel with no invoice that day gets an alert.
The prototype has one channel, the test Gmail inbox. The supplier portal and the government e-invoicing feeds come later in the work plan.
Fixed rules, no model call.
"""
from datetime import date, timedelta

CHANNELS = ["Gmail"]   # every channel the agent watches. An invoice says which one it came from, Gmail if it does not


def channel_of(inv):
    return inv.get("channel") or "Gmail"


def last_working_day(as_of):
    d = date.fromisoformat(str(as_of)[:10]) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def quiet(invoices, as_of, channels=CHANNELS):
    """[{"channel", "day"}] for each channel with no invoice received on the last working day before as_of."""
    day = last_working_day(as_of).isoformat()
    seen = {channel_of(i) for i in invoices if (i.get("email") or {}).get("received_at", "")[:10] == day}
    return [{"channel": c, "day": day} for c in channels if c not in seen]


def alert_text(q, mention=None):
    d = date.fromisoformat(q["day"])
    who = f"{mention} " if mention else ""
    return (f"{who}Channel alert: no invoices came in by {q['channel']} on {d.strftime('%a')}, "
            f"{d.strftime('%b')} {d.day}. Can you check the inbox connection?")
