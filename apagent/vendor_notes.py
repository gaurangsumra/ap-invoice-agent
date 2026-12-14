"""Notes to vendors, sent by email through the agent's own Gmail (the test inbox).

When the vendor owns a mismatch (an unreadable invoice, or lines that don't add up) and the AP person clicks
Approve, the agent emails the vendor asking for a revised invoice.

In the demo every vendor is fictional, on a .example address that cannot receive mail. So the note goes to the
test inbox itself, tagged with the vendor's name: agent+tindlewood@gmail.com. Gmail delivers it to the same
inbox, so it shows up live in the demo. The guardrail (check_send_to) refuses any other address.

The note points back to the vendor's original email (In-Reply-To), and carries a header so the agent never reads
its own note as a new invoice.
"""
import base64
import re
from email.message import EmailMessage

from . import rails
from .vendor_email import message_id_header

NOTE_HEADER = "X-AP-Agent-Note"


def tag_for(vendor_name):
    """Tindlewood Hydraulics -> tindlewood."""
    words = re.findall(r"[a-z0-9]+", str(vendor_name or "").lower())
    return words[0] if words else "vendor"


def address_for(inbox, vendor_name):
    """The test inbox with the vendor's tag: agent@gmail.com -> agent+tindlewood@gmail.com."""
    local, domain = _split(inbox)
    return f"{local.split('+', 1)[0]}+{tag_for(vendor_name)}@{domain}"


def _split(inbox):
    inbox = str(inbox or "").strip().lower()
    if inbox.count("@") != 1 or not all(inbox.split("@")):
        raise rails.RailError("The test inbox address is not known, so no note to a vendor can be sent")
    return inbox.split("@")


def check_send_to(to, inbox):
    """Guardrail: a vendor note may only go to the test inbox itself, with a +tag. Nothing else, ever."""
    local, domain = _split(inbox)
    base = local.split("+", 1)[0]
    if not re.fullmatch(rf"{re.escape(base)}\+[a-z0-9]+@{re.escape(domain)}", str(to or "").strip().lower()):
        raise rails.RailError(f"Dummy data only. A vendor note may only go to the test inbox ({base}+tag@{domain}). "
                              f"Refused: {to}")


def body_text(finding, result, settings, signed_by):
    """The email's words, before anyone edits them."""
    number = result.invoice_number or "with no number"
    team = settings.contacts["ap_team"]
    return (
        f"Hi {result.vendor_name} team,\n\n"
        f"We can't process invoice {number} yet. {finding.what}. {finding.why}\n\n"
        f"Could you reply with a revised invoice?\n\n"
        f"Thanks,\n{signed_by}, {team.get('role', 'AP team')}, {settings.client_name}\n"
    )


def build(finding, result, settings, inbox, signed_by, body=None):
    """One vendor note as an email, ready to send. body: the AP person's edited text, if they edited it.
    Copy rules are checked before it leaves."""
    to = address_for(inbox, result.vendor_name)
    check_send_to(to, inbox)
    number = result.invoice_number or "with no number"
    subject = f"Revised invoice requested: {number}"
    body = body or body_text(finding, result, settings, signed_by)
    rails.check_copy([subject, body])
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg[NOTE_HEADER] = f"{result.invoice_number or ''} {finding.code}".strip()
    if result.message_id:
        msg["In-Reply-To"] = msg["References"] = message_id_header({"message_id": result.message_id})
    msg.set_content(body)
    return msg


def raw(msg):
    """The form Gmail's send call takes."""
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def is_agent_note(headers):
    """True for the agent's own notes, so the inbox reader skips them. headers: {name: value}."""
    return any(k.lower() == NOTE_HEADER.lower() for k in (headers or {}))


def deliver(effects, google):
    """Send every vendor note among the effects. Each address is checked again right before sending.
    Returns the effects that were sent. The Slack step calls this after decisions.apply."""
    sent = []
    inbox = None
    for e in effects:
        if e.kind != "send_note" or e.email is None:
            continue
        inbox = inbox or google.inbox_address()
        check_send_to(e.email["To"], inbox)
        google.send_email(raw(e.email))
        sent.append(e)
    return sent
