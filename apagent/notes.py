"""The draft note the owner gets when the AP person approves a card's suggested action.

The text is a fixed template per mismatch, filled with the run's own facts, so the wording is the same every run
and follows the copy rules. The AP person can edit it in Slack ("Edit draft") before approving.
A note to the vendor is an email (vendor_notes.py). A note to anyone else goes to their Slack channel.
"""
import re

# What the owner is asked, by mismatch. Plain questions they can answer in one line.
QUESTION = {
    "VENDOR_UNKNOWN": "Do we work with this vendor? If so, please add them to the vendor list.",
    "UNREADABLE": "Please send a revised invoice with every field filled in.",
    "LINES_DONT_ADD_UP": "Please send a revised invoice where the lines add up to the total.",
    "PO_CLOSED": "Do we pay this against the closed PO, or is there a new one?",
    "PO_LINE_INCOMPLETE": "Could you fill in the blank field on the PO line?",
    "RECEIPT_INCOMPLETE": "Could you fill in the blank field on the receipt row?",
    "MISSING_PO": "Which PO should this invoice go against?",
    "VENDOR_DIFFERS": "Which PO should this invoice go against?",
    "LINE_NOT_ON_PO": "Which PO line should this item go against?",
    "CURRENCY_DIFFERS": "Which currency is right?",
    "UNIT_DIFFERS": "Which unit is right, and how do the two compare?",
    "PRICE_ABOVE": "Which price is right?",
    "PRICE_BELOW": "Which price is right?",
    "OVER_PO_QTY": "Do we accept the extra quantity?",
    "OVER_RECEIPT": "Do we accept the extra quantity received?",
    "NO_RECEIPT": "Did the goods arrive? If so, please record the receipt.",
    "SHORT_RECEIPT": "When does the rest arrive?",
    "DUPLICATE": "Is this a second copy of the same invoice?",
}


def key(result, finding):
    """One draft per invoice email and mismatch."""
    return f"{result.message_id}|{finding.code}"


def _facts(finding, result):
    """What's wrong, in whole sentences for a person (the card keeps its short lines), and the ask. The ask names
    the thing it asks about, such as the PO number, instead of "it" (Gaurang's edit of the FP-5534 note, Dec 12)."""
    what, why, code = finding.what, finding.why, finding.code
    ask = QUESTION.get(code, "Could you take a look?")
    po = result.proposed_po
    if po and code in ("MISSING_PO", "VENDOR_DIFFERS", "LINE_NOT_ON_PO"):
        lead = "There's no PO number on the invoice." if code == "MISSING_PO" else f"{what}."
        return (f"{lead} Likely PO: {po}, the only open {result.vendor_name} PO with these items.",
                f"Can you confirm {po} is the right PO?")
    m = re.match(r"Price (\$[\d,.]+) vs PO (\$[\d,.]+), (\$[\d,.]+) (over|under)$", what)
    if m and code in ("PRICE_ABOVE", "PRICE_BELOW"):
        inv, onpo, diff, way = m.groups()
        return (f"The invoice price is {inv} against {onpo} on the PO, {diff} {way} in total. That's {why[0].lower()}{why[1:]}",
                f"Which price is right, {inv} or {onpo}?")
    m = re.match(r"No goods receipt after (\d+) working days?$", what)
    if m and code == "NO_RECEIPT":
        on = f" on {result.po_number}" if result.po_number else ""
        return f"There's no goods receipt{on} yet, {m.group(1)} working days after the invoice came in.", ask
    m = re.match(r"Billed ([\d,]+), received ([\d,]+), (\$[\d,.]+) not received after (\d+) working days?$", what)
    if m and code == "SHORT_RECEIPT":
        billed, got, short, days = m.groups()
        return (f"The invoice bills {billed}, but only {got} were received. That leaves {short} of goods missing after "
                f"{days} working days.", ask)
    if code == "PO_CLOSED":
        return f"{what}, so we can't match the invoice to it.", ask
    return f"{what}. {why}", ask


def draft(finding, result, settings, signed_by=None):
    """The note to the owner, before anyone edits it. A polite ask first, the facts in whole sentences, the ask
    naming what it's about, and a short "Thanks!" (Slack already shows who sent it)."""
    contact = settings.contacts.get(finding.owner) or {}
    who = contact.get("name") or "team"
    on_po = f" ({result.po_number})" if result.po_number and not result.proposed_po else ""
    facts, ask = _facts(finding, result)
    return (f"Hi {who}, could you please help with invoice {result.invoice_number} from {result.vendor_name}{on_po}? "
            f"{facts} {ask} Thanks!")
