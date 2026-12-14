"""Every Slack message the agent posts, built as plain data so tests can read it.

A run posts a summary line in the channel. Its thread holds one numbered card per mismatch, each with its own
Approve, Reject and Edit draft buttons and its draft note as a reply, then one "Ready to post" message for the
matched invoices, with Approve and Reject per invoice. No Approve all: batch approval is a month 2 to 4 step
in the launch plan. A click acts at once and the card
or row then shows who decided and what happened.
"""
from datetime import date
import re
from urllib.parse import quote

from .cards import person
from .match import DUPLICATE, HELD, OWNER_LABEL, READY, REPLACED, WAITING, usd

ROWS_PER_MESSAGE = 20   # Slack allows 50 blocks a message. Each row takes 2, so a long list splits.


def esc(text):
    """Slack treats &, < and > as markup."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def day(iso):
    d = date.fromisoformat(str(iso)[:10])
    return f"{d.strftime('%b')} {d.day}"


def _section(text, block_id=None):
    b = {"type": "section", "text": {"type": "mrkdwn", "text": text}}
    if block_id:
        b["block_id"] = block_id
    return b


def esc_links(text):
    """Escape for Slack, keeping the agent's own <url|label> links clickable."""
    out, last = [], 0
    for m in re.finditer(r"<https://[^|<>\s]+\|[^<>]+>", str(text)):
        out.append(esc(text[last:m.start()]) + m.group(0))
        last = m.end()
    return "".join(out) + esc(str(text)[last:])


def link(url, label):
    """" · <url|label>", or "" with no url (local files)."""
    return f" · <{url}|{label}>" if url else ""


def gmail_search(inbox, query):
    """A Gmail search in the named inbox, such as the sent revised-invoice request."""
    if not inbox:
        return None
    return f"https://mail.google.com/mail/u/?authuser={quote(inbox, safe='@')}#search/{quote(query, safe='')}"


def _context(text):
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _button(label, action_id, value, style=None):
    b = {"type": "button", "action_id": action_id, "value": value, "text": {"type": "plain_text", "text": label}}
    if style:
        b["style"] = style
    return b


def gmail_link(inbox, message_id_header):
    """A link that opens one email in the test inbox: Gmail's search by the email's own Message-ID header.
    authuser picks the right inbox when the browser is signed in to several Google accounts."""
    mid = (message_id_header or "").strip().strip("<>")
    if not inbox or not mid:
        return None
    return (f"https://mail.google.com/mail/u/?authuser={quote(inbox, safe='@')}"
            f"#search/rfc822msgid%3A{quote(mid, safe='')}")


def invoice_links(invoices, inbox):
    """{message_id: link} for invoices read from Gmail. Local seed invoices have no email header, so no link:
    Slack cannot open a file on this Mac."""
    out = {}
    for inv in invoices:
        link = gmail_link(inbox, (inv.get("email") or {}).get("message_id_header"))
        if link:
            out[inv.get("message_id")] = link
    return out


def documents(inv_link, rec):
    """The approver checks the three documents before deciding: [invoice, PO, goods receipt], linked where possible."""
    parts = [f"<{inv_link}|Invoice>"] if inv_link else []
    po = (rec or {}).get("po")
    parts.append(f"<{po['url']}|{po['label']}>" if po else "No PO found")
    rc = (rec or {}).get("receipt")
    parts.append(f"<{rc['url']}|{rc['label']}>" if rc else "No goods receipt yet")
    return parts


def _open(link):
    return f" · <{link}|Open invoice>" if link else ""


def summary(settings, results, as_of, received, period=None, scope=None):
    """"Halbrook AP run · Run date: Fri, Dec 11 · Scope: last 7 days, Dec 5 to Dec 11 · 6 invoices: 2 matched,
    4 with mismatches". scope: what the run covers. Without one, every invoice received by the run date."""
    n = lambda kind: sum(r.posting == kind for r in results)  # noqa: E731
    d = date.fromisoformat(str(as_of)[:10])
    counts = [f"{n(READY)} matched", f"{n(HELD) + n(DUPLICATE)} with mismatches"]
    if n(WAITING):
        counts.append(f"{n(WAITING)} waiting for a receipt")
    if n(REPLACED):
        counts.append(f"{n(REPLACED)} replaced by a revised copy")
    return " · ".join([f"{settings.client_name} AP run", f"Run date: {d.strftime('%a')}, {day(as_of)}",
                       f"Scope: {scope or period or f'every invoice received by {day(as_of)}'}",
                       f"{received} invoices: {', '.join(counts)}"])


def cards(results):
    """[(number, result, finding)] in the order they are posted: every mismatch, waits included. Findings on one
    invoice with the same check, action and owner, and no draft, share one card (the fake invoice's lookalike
    sender and new bank account are one decision, so one Approve or Reject)."""
    import dataclasses
    out = []
    for r in results:
        groups = []
        for f in r.mismatches:
            g = next((g for g in groups if not f.draft_note and not g[0].draft_note
                      and (g[0].check, g[0].action, g[0].owner) == (f.check, f.action, f.owner)), None)
            if g:
                g.append(f)
            else:
                groups.append([f])
        for g in groups:
            f = g[0] if len(g) == 1 else dataclasses.replace(
                g[0], why=g[0].why + "".join(f"\n{x.what}\n{x.why}" for x in g[1:]), amount=None)
            out.append((len(out) + 1, r, f))
    return out


def actionable(result):
    """Waiting invoices are rechecked by the agent. Every other mismatch gets buttons."""
    return result.posting in (HELD, DUPLICATE)


def decidable(result, finding):
    """A card gets buttons when its invoice is held and the finding is not a wait the agent rechecks itself."""
    return actionable(result) and not finding.code.endswith("_WAITING")


def card(n, result, finding, settings, key, draft=False, outcome=None, link=None, records=None):
    """One mismatch card. outcome: what happened after a click, shown in place of the buttons.
    link: the invoice's email in the test inbox, kept after the card is decided."""
    what, why = finding.what, finding.why
    amount = ""
    if finding.amount and "$" not in what:
        amount = f" · Invoice total {usd(finding.amount)}" if finding.amount == result.total else f" · {usd(finding.amount)}"
    owner = f" · {OWNER_LABEL}: {person(finding.owner, result, settings, mention=True)}" if finding.owner else ""
    docs = f"Documents: {' · '.join(documents(link, records))}" if records is not None else ""
    head_link = "" if records is not None else _open(link)
    head = f"*{n} · {esc(result.invoice_number)} · {esc(result.vendor_name)}*{head_link}\nCheck: {esc(finding.check_name)}"
    facts = f"{esc(what)}{amount}\n{esc(why)}"
    action = f"Suggested action: {esc(finding.action)}{owner}"
    text = f"{head}\n{facts}\n{action}"
    # Short blocks: Slack folds a long block behind "Show more", which hid the suggested action on a card with two
    # findings. The links go in their own small block under the card for the same reason.
    blocks = [_section(head), _section(facts), _section(action)] + ([_context(docs)] if docs else [])
    text = text + (f"\n{docs}" if docs else "")
    if outcome:
        blocks.append(_context(esc_links(outcome)))
    elif decidable(result, finding):
        # Approve and Reject are for posting. A card's buttons say what they do.
        if draft:
            to = "Send email" if finding.owner == "vendor" else \
                f"Send to {(settings.contacts.get(finding.owner) or {}).get('name') or 'owner'}"
            buttons = [_button(to, "card_approve", key, "primary"), _button("Edit draft", "edit_draft", key),
                       _button("Don't send", "card_reject", key, "danger")]
        else:
            buttons = [_button("Agree, flag it", "card_approve", key, "primary"),
                       _button("Not a problem", "card_reject", key, "danger")]
        blocks.append({"type": "actions", "block_id": "card", "elements": buttons})
    else:
        blocks.append(_context("Nothing to decide yet. The agent rechecks daily until the goods are in."))
    return text, blocks


def draft_reply(finding, result, settings, text, edited=False, learned=None):
    """The draft note, posted as a reply under its card. learned: (who, invoice) when it starts from a rewrite."""
    if finding.owner == "vendor":
        head = f"Draft email to {result.vendor_name} (goes to the test inbox):"
    else:
        c = settings.contacts.get(finding.owner) or {}
        head = f"Draft to {person(finding.owner, result, settings)} in {c.get('channel', 'Slack')}:"
    if learned:
        head = head[:-1] + f", in {learned[0]}'s wording from {learned[1]}:"
    return f"*{esc(head)}*\n{esc(text)}" + ("\n_Edited_" if edited else "")


def reason_box(key, draft=False):
    """The pop-up on Don't send or Not a problem: why, in one optional line, so the agent has something to learn."""
    title = "Don't send" if draft else "Not a problem"
    return {
        "type": "modal", "callback_id": "reject_reason", "private_metadata": key,
        "title": {"type": "plain_text", "text": title},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [{"type": "input", "block_id": "reason", "optional": True,
                    "label": {"type": "plain_text", "text": "What should the agent have done instead?"},
                    "element": {"type": "plain_text_input", "action_id": "text", "multiline": True,
                                "placeholder": {"type": "plain_text", "text": "Optional, one line is enough"}}}],
    }


def ready_line(r, settings):
    extra = " · revised copy" if r.replaces else ""
    notes = [f.what for f in r.notes if f.code not in ("REVISED_COPY",)]
    note = f" · {notes[0]}" if notes else ""
    return (f"{esc(r.invoice_number)} · {esc(r.vendor_name)} · {usd(r.total)}{extra}{esc(note)} · "
            f"Approver: {person(r.approver, r, settings, mention=True)}")


def ready(results, settings, as_of, outcomes, start=0, part=(1, 1), total=None, links=None, records=None):
    """The Ready to post message. outcomes: {message_id: text} for rows already decided.
    total: matched invoices across every part, when the list is split. links: {message_id: Open invoice link}."""
    links = links or {}
    title = (f"*Ready to post ({total or len(results)})* · "
             f"approve each one to post it to Entries")
    if part[1] > 1:
        title += f" · part {part[0]} of {part[1]}"
    blocks = [_section(title)]
    open_rows = 0
    for i, r in enumerate(results):
        rec = (records or {}).get(r.message_id)
        tail = (" · " + " · ".join(documents(links.get(r.message_id), rec))) if rec is not None \
            else _open(links.get(r.message_id))
        blocks.append(_section(f"{start + i + 1} · {ready_line(r, settings)}{tail}",
                               block_id=f"line_{i}"))
        if r.message_id in outcomes:
            blocks.append(_context(esc_links(outcomes[r.message_id])))
        else:
            open_rows += 1
            blocks.append({"type": "actions", "block_id": f"row_{i}", "elements": [
                _button("Approve", "post_approve", r.message_id, "primary"),
                _button("Reject", "post_reject", r.message_id, "danger")]})
    return title, blocks


def parts(items):
    """Items split into messages that fit Slack's limit: [(start, items, (k, total))]."""
    chunks = [items[i:i + ROWS_PER_MESSAGE] for i in range(0, len(items), ROWS_PER_MESSAGE)] or [[]]
    return [(i * ROWS_PER_MESSAGE, c, (i + 1, len(chunks))) for i, c in enumerate(chunks)]


def draft_editor(key, text, title="Edit draft"):
    """The pop-up where the AP person changes a draft before approving it."""
    return {
        "type": "modal", "callback_id": "draft_edit", "private_metadata": key,
        "title": {"type": "plain_text", "text": title},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [{"type": "input", "block_id": "draft",
                    "label": {"type": "plain_text", "text": "Draft note"},
                    "element": {"type": "plain_text_input", "action_id": "text", "multiline": True,
                                "initial_value": text}}],
    }
