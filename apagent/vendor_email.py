"""Build each dummy vendor email with its invoice PDF attached, ready to place in the test inbox.

Nothing is ever sent. Step 3's seed script places these straight into the test inbox with Gmail's insert call,
from fictional senders on .example addresses. Each email carries a fixed Message-ID, so placing them twice is caught.
"""
import base64
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime

from . import pdf

SEED_DOMAIN = "ap-agent-seed.example"


def message_id_header(inv):
    return f"<{inv['message_id']}@{SEED_DOMAIN}>"


def build(inv, vendor, to_address="me"):
    msg = EmailMessage()
    msg["From"] = inv["email"]["from"]
    msg["To"] = to_address
    msg["Subject"] = inv["email"]["subject"]
    msg["Date"] = format_datetime(datetime.fromisoformat(inv["email"]["received_at"]))
    msg["Message-ID"] = message_id_header(inv)
    msg.set_content(f"Hello,\n\nPlease find attached invoice {inv.get('invoice_number') or ''}.\n\n"
                    f"Thank you,\n{vendor['name']} billing\n\n(Dummy email for a prototype demo.)\n")
    msg.add_attachment(pdf.render(inv, vendor), maintype="application", subtype="pdf",
                       filename=f"{inv.get('invoice_number') or inv['message_id']}.pdf")
    return msg


def raw(msg):
    """The form Gmail's insert call takes."""
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
