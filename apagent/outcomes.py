"""What happens after Submit on the Decisions message: post approved invoices, send approved notes, record the
requests for revised invoices, and report what went in. Slack calls this; tests call it with stand-ins.

post_to_channel(channel, text) is how a note reaches procurement or the warehouse.
"""
from . import entries as entries_mod, rails, vendor_notes


def execute(effects, results, choices, store, settings, as_of, post_to_channel, google=None):
    """Carry out every effect. Returns the report lines. Each step is guarded, so one failure is reported and the
    rest still happen."""
    by_message = {r.message_id: r for r in results}
    entries = store.load_entries()
    changed = False
    lines, problems = [], []

    posted = []
    for e in effects:
        if e.kind != "post":
            continue
        try:
            entries, now = entries_mod.post(entries, by_message[e.message_id], choices[e.message_id], as_of, settings)
        except rails.RailError as err:
            problems.append(f"{e.invoice_number} was not posted. {err}")
            continue
        changed = changed or now
        posted.append(e.invoice_number)
    if posted:
        lines.append(f"Posted to Entries ({len(posted)}): {', '.join(posted)}")

    for e in effects:
        if e.kind == "send_note" and e.channel:
            try:
                uid = (settings.contacts.get(e.owner) or {}).get("slack_user") if e.owner else None
                tag = f" · <@{uid}>" if uid else ""  # a real @mention, so the owner is notified
                post_to_channel(e.channel, f"*Invoice {e.invoice_number}*{tag}\n{e.note}")
                lines.append(f"Note sent: {e.invoice_number} to {e.to} in {e.channel}")
            except Exception as err:  # noqa: BLE001 - reported, never hidden
                problems.append(f"Note for {e.invoice_number} not sent: {err}")

    vendor = [e for e in effects if e.kind == "send_note" and e.email is not None]
    if vendor and google is not None:
        try:
            sent = vendor_notes.deliver(vendor, google)
            entries, marked = entries_mod.record_vendor_notes(entries, sent, as_of)
            changed = changed or bool(marked)
            for e in sent:
                lines.append(f"Emailed: {e.invoice_number} revised invoice requested from {e.to}")
        except Exception as err:  # noqa: BLE001
            problems.append(f"Vendor email not sent: {err}")
    for e in effects:
        if e.kind == "send_note" and e.email is None and not e.channel:
            lines.append(f"{e.invoice_number}: {e.text}")

    for e in effects:
        if e.kind in ("agreed", "handled_by_person"):
            lines.append(f"{e.invoice_number}: {e.text}")
        if e.kind == "refused":
            problems.append(f"{e.invoice_number}: {e.text}")

    if changed:
        store.save_entries(entries)
    return lines + problems, entries
