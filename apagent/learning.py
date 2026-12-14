"""The agent learns the team's wording (agreed 2026-12-12).

When someone rewrites a draft and sends it, the rewrite is saved with the correction (Corrections tab: the agent's
draft and the words sent). The next draft for the same kind of mismatch starts from that rewrite, with the new
invoice's facts put in its place: names, invoice and PO numbers, amounts, percentages, counts. The AP team still
reviews and sends every note. Rules (tolerances, owners, the approval limit) do not change this way: those wait for
the AP lead and Finance IT.

How the facts are swapped: the agent's own draft for the edited invoice and its draft for the new invoice come from
the same template, so their facts line up one to one. Each fact in the rewrite that matches a fact in the old draft
is replaced by the fact in the same position of the new draft. If the two drafts don't line up, the agent keeps its
own wording rather than guess.
"""
import re

FACT = re.compile(r"\$[\d,]+\.\d{2}|\d+(?:\.\d+)?%|\bPO-\d+\b|\b[A-Z]{2}-\d{4}\b|\*{4}\d{4}|\b\d[\d,]*\b")
_SLOT = re.compile(r"\{(t\d+|name\d+)\}")


def facts(text):
    return FACT.findall(text or "")


def template(edited, agent_draft, names):
    """The rewrite with its facts and names as numbered slots, or None if it can't be learned from.
    names: the people and vendor the draft names, in a fixed order (owner, vendor, signer)."""
    if not edited or not agent_draft:
        return None
    t = edited
    for i, n in enumerate(names):
        if n:
            t = t.replace(n, "{name%d}" % i)
    old = facts(agent_draft)
    index = {}
    for i, v in enumerate(old):
        index.setdefault(v, i)
    return FACT.sub(lambda m: "{t%d}" % index[m.group(0)] if m.group(0) in index else m.group(0), t)


def apply(learned, agent_draft_now, agent_draft_then, names):
    """The learned wording with today's facts, or None when today's draft doesn't line up with the one it was
    learned from (then the agent keeps its own wording)."""
    if not learned or not agent_draft_then:
        return None
    then, now = facts(agent_draft_then), facts(agent_draft_now)
    if len(then) != len(now):
        return None

    def fill(m):
        slot = m.group(1)
        if slot.startswith("name"):
            i = int(slot[4:])
            return names[i] if i < len(names) and names[i] else m.group(0)
        i = int(slot[1:])
        return now[i] if i < len(now) else m.group(0)
    text = _SLOT.sub(fill, learned)
    return None if _SLOT.search(text) else text


def latest_rewrite(corrections, kind, owner_kind):
    """The newest rewrite the team sent for this kind of mismatch and recipient (a person, or a vendor email)."""
    for c in reversed(corrections or []):
        if (c.get("did") == "Edited the note" and c.get("mismatch_type") == kind and c.get("note")
                and c.get("draft") and (c.get("to") or "person") == owner_kind):
            return c
    return None
