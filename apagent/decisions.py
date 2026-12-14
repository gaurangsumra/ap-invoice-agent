"""The Decisions message: one row per item, Approve or Reject, one Submit. Step 4 draws it in Slack.
This file decides what each choice does, so it can be tested without Slack.

Approve on a matched invoice      -> post it to Entries (step 5)
Approve on a mismatch with a note -> send the note to the owner's channel. The invoice stays held
                                     If the vendor owns it, the note is an email to the test inbox, tagged with the vendor
Approve on a mismatch, no note    -> the suggested action is agreed and logged. Nothing is sent
Reject                            -> the AP person handles it. Nothing is sent, the invoice stays held, the agent logs who
Approve from the wrong person     -> refused and shown. Nothing posts. Only the card's approver can post (rails.check_can_post)
No choice                         -> nothing happens. The item comes back on the next run
Waiting invoices get no row, nor an earlier copy that a revised invoice replaced. The agent rechecks them daily. An invoice already posted gets no row.
Choices are keyed on the email's message ID, so two invoices with the same number never share a choice.
"""
from dataclasses import dataclass

from . import notes, rails, vendor_notes
from .cards import person
from .match import DUPLICATE, HELD, READY, REPLACED, WAITING, _norm, usd

APPROVE, REJECT = "approve", "reject"


@dataclass
class Row:
    message_id: str
    invoice_number: str
    vendor_id: str
    kind: str      # "post" or "action"
    label: str     # what the row says in Slack


@dataclass
class Effect:
    kind: str      # "post", "send_note", "agreed", "handled_by_person", "refused"
    invoice_number: str
    by: str
    channel: str = None
    to: str = None
    text: str = ""
    email: object = None   # a vendor note, ready for vendor_notes.deliver
    message_id: str = None  # the email the item came from
    note: str = ""          # the words sent to the owner
    owner: str = None       # the owner's role, so the note can @mention them in Slack


def rows_for(results, settings, entries=()):
    posted = {(e["vendor_id"], _norm(e["invoice_number"])) for e in entries if e.get("status") == "posted"}
    rows = []
    for r in results:
        if r.posting == READY and (r.vendor_id, _norm(r.invoice_number)) in posted:
            continue  # already in the books
        if r.posting == READY:
            approver = person(r.approver, r, settings)
            revised = "revised copy, " if r.replaces else ""
            rows.append(Row(r.message_id, r.invoice_number, r.vendor_id, "post",
                            f"{r.invoice_number} · {r.vendor_name} · {usd(r.total)} · {revised}matched, post it · "
                            f"Approver: {approver}"))
        elif r.posting in (HELD, DUPLICATE):
            f = r.mismatches[0]
            rows.append(Row(r.message_id, r.invoice_number, r.vendor_id, "action",
                            f"{r.invoice_number} · {r.vendor_name} · {f.action}"))
        elif r.posting in (WAITING, REPLACED):
            continue
    return rows


def apply(rows, choices, results, settings, inbox=None, drafts=None):
    """choices: {message_id: {"choice": "approve" | "reject", "by": "<name>", "user": "<Slack user ID>"}}.
    inbox: the test inbox address. Vendor notes are emailed to it, tagged with the vendor's name.
    Without it, a vendor note is drafted but not sent.
    drafts: {notes.key: text} for notes the AP person edited in Slack. Returns (effects, row texts)."""
    drafts = drafts or {}
    by_message = {r.message_id: r for r in results}
    effects, shown = [], []
    for row in rows:
        c = choices.get(row.message_id)
        if not c or c.get("choice") not in (APPROVE, REJECT) or not c.get("by"):
            shown.append(f"{row.label} · no choice, comes back next run")
            continue
        r = by_message[row.message_id]
        name = c["by"]
        first_new = len(effects)
        shown.append(f"{row.label} · {'Approve' if c['choice'] == APPROVE else 'Reject'}, chosen by {name}")
        if c["choice"] == REJECT:
            effects.append(Effect("handled_by_person", r.invoice_number, name, message_id=r.message_id,
                                  text=f"{name} took {r.invoice_number} on. Nothing was sent"))
            continue
        if row.kind == "post":
            try:
                rails.check_can_post(r, c, settings)
            except rails.RailError as err:
                effects.append(Effect("refused", r.invoice_number, name, message_id=r.message_id,
                                      text=f"Approve refused. {err}"))
                shown[-1] = f"{row.label} · Approve refused, {name} is not the approver"
                continue
            effects.append(Effect("post", r.invoice_number, name, message_id=r.message_id,
                                  text=f"{r.invoice_number} posted, approved by {name}"))
            continue
        for f in r.mismatches:
            effects.append(action_effect(r, f, name, settings, inbox, drafts))
        for e in effects[first_new:]:
            e.message_id = e.message_id or r.message_id
    return effects, shown


def action_effect(r, f, name, settings, inbox=None, drafts=None):
    """What approving one card's suggested action does: send its note (Slack channel, or email for the vendor),
    or, when there is no note, log the action as agreed."""
    drafts = drafts or {}
    if not (f.draft_note and f.owner):
        return Effect("agreed", r.invoice_number, name, message_id=r.message_id,
                      text=f"{f.action}. Agreed by {name}. Nothing was sent")
    if f.owner == "vendor":
        if not inbox:
            return Effect("send_note", r.invoice_number, name, to=person("vendor", r, settings), message_id=r.message_id,
                          text=f"Note for {r.vendor_name} drafted. Not sent: the test inbox is not connected")
        msg = vendor_notes.build(f, r, settings, inbox, name, body=drafts.get(notes.key(r, f)))
        return Effect("send_note", r.invoice_number, name, to=msg["To"], email=msg, message_id=r.message_id,
                      text=f"Emailed {r.vendor_name} for a revised invoice ({msg['To']})")
    contact = settings.contacts[f.owner]
    text = drafts.get(notes.key(r, f)) or notes.draft(f, r, settings, signed_by=name)
    rails.check_copy([text])
    return Effect("send_note", r.invoice_number, name, channel=contact.get("channel"), to=person(f.owner, r, settings),
                  message_id=r.message_id, note=text, owner=f.owner,
                  text=f"Sent to {contact['name']} in {contact.get('channel')}")


def act(r, finding, choice, settings, inbox=None, drafts=None):
    """One click on one card (finding) or one Ready to post row (finding None). Returns [Effect].

    choice: {"choice": "approve" | "reject", "by": "<name>", "user": "<Slack user ID>"}."""
    name = choice.get("by") or "someone"
    if choice.get("choice") == REJECT:
        text = f"{name} will handle it. Nothing was sent" if finding else f"Not posted. {name} will handle it"
        return [Effect("handled_by_person", r.invoice_number, name, message_id=r.message_id, text=text)]
    if finding is None:
        try:
            rails.check_can_post(r, choice, settings)
        except rails.RailError as err:
            return [Effect("refused", r.invoice_number, name, message_id=r.message_id, text=f"Approve refused. {err}")]
        return [Effect("post", r.invoice_number, name, message_id=r.message_id,
                       text=f"Posted to Entries, approved by {name}")]
    return [action_effect(r, finding, name, settings, inbox, drafts)]
