"""Step 3 live: the test Gmail inbox is the shared AP inbox.

    ensure_seeded   places the Dec 11 dummy vendor emails, PDFs attached, once. Placing twice is caught by
                    each email's fixed Message-ID. Nothing is sent: Gmail's insert call files them directly.
    deliver_later   emails dated after Dec 11 (the revised LE-0944) arrive only when a run reaches their date
    fetch           the PDF emails in the inbox received by the run date, skipping the agent's own notes
    read_all        each PDF read by Claude (reader.py), once per PDF thanks to the cache
    reset           puts the inbox back: demo emails added later go to trash, a Dec 11 email whose PDF no longer
                    matches the dummy data (after the data changed) is replaced, and any missing one is placed

Only emails on the seed's own Message-ID domain are ever trashed. Anything else in the inbox is left alone.
"""
from datetime import datetime
from email.utils import parsedate_to_datetime

from . import reader, vendor_email
from .vendor_notes import is_agent_note

PDF_QUERY = "in:inbox has:attachment filename:pdf"


def _headers(msg):
    return {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}


def _get(headers, name):
    return next((v for k, v in headers.items() if k.lower() == name.lower()), "")


def _present(google, inv):
    return bool(google.list_messages(f"rfc822msgid:{vendor_email.message_id_header(inv).strip('<>')}"))


def _place(google, invoices, vendors):
    by_name = {v["name"]: v for v in vendors}
    placed = 0
    for inv in invoices:
        if not _present(google, inv):
            google.insert_email(vendor_email.raw(vendor_email.build(inv, by_name[inv["vendor_name"]])))
            placed += 1
    return placed


def ensure_seeded(google, invoices, vendors):
    """Returns how many emails were placed now (0 when they are all there already)."""
    return _place(google, invoices, vendors)


def deliver_later(google, later, vendors, as_of):
    """Emails dated after the demo day arrive once the run date reaches them."""
    due = [i for i in later if i["email"]["received_at"][:10] <= str(as_of)[:10]]
    return _place(google, due, vendors)


def message_id_of(headers, gmail_id):
    """Our own ID for an email: the seed ID for demo emails, else Gmail's ID."""
    raw = _get(headers, "Message-ID").strip()
    suffix = f"@{vendor_email.SEED_DOMAIN}>"
    if raw.startswith("<") and raw.endswith(suffix):
        return raw[1:-len(suffix)]
    return f"gmail-{gmail_id}"


def _pdf_part(part):
    if (part.get("filename") or "").lower().endswith(".pdf") and part.get("body", {}).get("attachmentId"):
        return part
    for p in part.get("parts", []) or []:
        found = _pdf_part(p)
        if found:
            return found
    return None


def fetch(google, as_of):
    """[(pdf bytes, email facts, message ID)] for every PDF email received by the run date, oldest first."""
    out = []
    for gid in google.list_messages(PDF_QUERY):
        msg = google.get_message(gid)
        headers = _headers(msg)
        if is_agent_note(headers):
            continue
        try:
            received = parsedate_to_datetime(_get(headers, "Date"))
        except (TypeError, ValueError):
            received = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000).astimezone()
        if received.date().isoformat() > str(as_of)[:10]:
            continue
        part = _pdf_part(msg.get("payload", {}))
        if not part:
            continue
        meta = {"from": _get(headers, "From"), "subject": _get(headers, "Subject"),
                "received_at": received.isoformat(),
                "message_id_header": _get(headers, "Message-ID").strip()}  # for the "Open invoice" link
        out.append((google.get_attachment(gid, part["body"]["attachmentId"]), meta, message_id_of(headers, gid)))
    return sorted(out, key=lambda x: x[1]["received_at"])


def read_all(google, client, cache_dir, as_of):
    """Every invoice in the inbox by the run date, read from its PDF."""
    return [reader.read(b, meta, mid, client, cache_dir) for b, meta, mid in fetch(google, as_of)]


def reset(google, seed_invoices, vendors):
    """Trash demo emails that were not in the Dec 11 inbox, and Dec 11 emails whose PDF is out of date, then make sure
    every Dec 11 email is there with the current PDF."""
    from . import pdf
    by_name = {v["name"]: v for v in vendors}
    expected = {i["message_id"]: pdf.render(i, by_name[i["vendor_name"]]) for i in seed_invoices}
    trashed = 0
    for gid in google.list_messages(PDF_QUERY):
        msg = google.get_message(gid)
        mid = message_id_of(_headers(msg), gid)
        if mid.startswith("gmail-"):
            continue  # not a demo email: never touched
        stale = False
        if mid in expected:
            part = _pdf_part(msg.get("payload", {}))
            stale = not part or google.get_attachment(gid, part["body"]["attachmentId"]) != expected[mid]
        if mid not in expected or stale:
            google.trash_message(gid)
            trashed += 1
    return trashed, ensure_seeded(google, seed_invoices, vendors)
