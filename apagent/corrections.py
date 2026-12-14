"""How the agent improves (launch plan), first two steps: "Team corrects an action in Slack", then
"Agent proposes a rule change". Fixed text only, no model call. The agent never changes a rule itself.

A correction is "Don't send" or "Not a problem" on a mismatch card (with the person's reason, if they give one), or a
note sent after the person rewrote it. Each one is a row on the Corrections tab. A rewrite is learned as wording for
the next note of that kind (learning.py). When the team overrules one mismatch type twice, the agent proposes a rule
change once, quoting the reasons.
The rest of the improvement loop (tested on past invoices, approved by the AP lead and Finance IT, the agent runs the new version)
happens outside the agent: someone updates the Settings Doc.
"""
from . import settings as settings_mod

PROPOSE_AT = 2
REJECTED, EDITED = "Rejected", "Edited the note"
TYPE_LABEL = {code: label for _, label, codes in settings_mod.MISMATCH_TYPES for code in codes}


def mismatch_type(finding):
    return TYPE_LABEL.get(finding.code, finding.code)


def row(as_of, result, finding, did, by, note="", reason="", draft="", to="person"):
    """One correction, as it reads in the log. note: the words sent after an edit. reason: why the person didn't
    take the suggested action, in their words. draft: the agent's own draft, so its wording can be learned.
    to: "person" (a Slack note) or "vendor" (an email)."""
    return {"date": str(as_of)[:10], "invoice_number": result.invoice_number, "check": finding.check_name,
            "mismatch_type": mismatch_type(finding), "suggested_action": finding.action, "did": did, "by": by,
            "note": note or "", "reason": reason or "", "draft": draft or "", "to": to}


def logged_text(n, correction):
    """What the thread is told: what was captured and what it changes. A rewrite of a note is used for the next note
    of that kind. A rule changes only after the AP lead and Finance IT approve it."""
    inv, kind, by = correction["invoice_number"], correction["mismatch_type"], correction["by"]
    if correction["did"] == EDITED:
        what = "email" if correction.get("to") == "vendor" else "note"
        return (f"Saved {by}'s rewrite of the {inv} {what}. The next \"{kind}\" {what} will start from it, and the AP "
                f"team still checks every one before it goes. No rule has changed.")
    reason = (correction.get("reason") or "").strip()
    saved = (f"Saved {by}'s reason for {inv}: \"{reason}\"." if reason else
             f"{by} didn't take the suggested action on {inv} and gave no reason, so there's nothing to learn from it "
             f"yet.")
    if n < PROPOSE_AT:
        nxt = (f"If the team overrules \"{kind}\" once more, the agent will propose a rule change for the AP lead and "
               f"Finance IT to approve.")
    elif n == PROPOSE_AT:
        nxt = f"That's {n} times for \"{kind}\", so the agent proposes a rule change below."
    else:
        nxt = f"That's {n} times for \"{kind}\". A rule change is already proposed."
    return f"{saved} No rule has changed. {nxt}"


def proposal_text(kind, rows):
    """The proposal quotes what the team said. The agent doesn't write the new rule: the AP lead and Finance IT do."""
    reasons = [f"\"{r['reason'].strip()}\" ({r['invoice_number']})" for r in rows if (r.get("reason") or "").strip()]
    said = f" Reasons given: {', '.join(reasons)}." if reasons else " No reasons were given."
    return (f"Rule change to approve for \"{kind}\": the team didn't take the suggested action {len(rows)} times.{said} "
            f"The AP lead and Finance IT turn this into a rule, test it on past invoices and decide. Nothing changes until "
            f"they update the Settings Doc.")


def record(store, correction):
    """Add one correction. Returns (times the team has overruled this mismatch type, the proposal to post or None).
    Only overrules count toward a rule change: a rewrite of a note is learned as wording. The proposal comes once,
    when the count first reaches PROPOSE_AT."""
    rows = store.load_corrections() + [correction]
    store.save_corrections(rows)
    overruled = [r for r in rows if r["mismatch_type"] == correction["mismatch_type"] and r.get("did") == REJECTED]
    n = len(overruled)
    due = correction.get("did") == REJECTED and n == PROPOSE_AT
    return n, (proposal_text(correction["mismatch_type"], overruled) if due else None)
