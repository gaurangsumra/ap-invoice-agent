"""Guardrails. Each one stops the run, or refuses an action, instead of letting a mistake through.

1. Dummy data only: every email address must be on a reserved .example domain.
2. Completeness: every invoice received is logged exactly once.
3. No posting without approval: only a matched invoice with an Approve from its named approver posts.
4. Copy rules: text a reviewer sees has no em dashes, no semicolons, no "exceptions", American spelling.
5. Secrets: keys are never printed. Anything shown is masked.
"""
import re


class RailError(RuntimeError):
    """A guardrail stopped the run. The message says which one and why."""


# ---------- 1. Dummy data only ----------
DUMMY_DOMAIN = re.compile(r"@[A-Za-z0-9.-]+\.example$")


def _address(text):
    text = str(text or "").strip()
    if "<" in text:
        text = text.split("<", 1)[1].rstrip(">").strip()
    return text.lower()


def check_dummy_only(data, settings=None):
    """Every vendor, sender and contact address must end in .example, a domain that can never receive mail."""
    found = []
    for v in data.get("vendors", []):
        found.append((f"vendor {v.get('vendor_id')}", v.get("email")))
    for inv in data.get("invoices", []):
        found.append((f"email {inv.get('message_id')}", (inv.get("email") or {}).get("from")))
    if settings is not None:
        for role, c in settings.contacts.items():
            if c.get("email"):
                found.append((f"contact {role}", c["email"]))
    bad = [f"{where}: {addr}" for where, addr in found if not DUMMY_DOMAIN.search(_address(addr))]
    if bad:
        raise RailError("Dummy data only. These addresses are not on a .example domain, so the run stopped: "
                        + ", ".join(bad))


# ---------- 2. Completeness ----------
def check_complete(invoices, results):
    """Invoices received = invoices logged, each email once."""
    received = [i.get("message_id") for i in invoices]
    logged = [r.message_id for r in results]
    if sorted(received) != sorted(logged):
        missing = sorted(set(received) - set(logged))
        extra = sorted(set(logged) - set(received))
        raise RailError(f"Completeness check failed: {len(received)} received, {len(logged)} logged. "
                        f"Not logged: {missing or 'none'}. Logged twice or unknown: {extra or 'none'}")
    if len(set(received)) != len(received):
        raise RailError("Completeness check failed: the same email was received twice in one batch")


# ---------- 3. No posting without approval ----------
def check_can_post(result, decision, settings):
    """Only an invoice that passed every check, approved by the person named as its approver, may post.

    The approver is the AP team or the AP lead, by amount. Who clicked is known by their Slack user ID,
    which must match the approver's "Slack user ID" in the Settings Doc. A name typed anywhere is not enough.
    """
    from .match import READY
    if result.posting != READY:
        raise RailError(f"{result.invoice_number} cannot post: it is {result.posting}, not matched")
    if not decision or decision.get("choice") != "approve" or not decision.get("by"):
        raise RailError(f"{result.invoice_number} cannot post without an Approve from a named person")
    contact = settings.contacts.get(result.approver) or {}
    who = f"{contact.get('name', '?')}, {contact.get('role', result.approver)}"
    expected = str(contact.get("slack_user") or "").strip()
    if not expected:
        raise RailError(f"No Slack user ID is set for {who} in the Settings Doc, "
                        f"so nobody can approve {result.invoice_number} yet")
    if str(decision.get("user") or "").strip() != expected:
        raise RailError(f"Only {who} can approve {result.invoice_number}. This Approve came from someone else")


# ---------- 4. Copy rules (brief section 10) ----------
BRITISH = {
    "colour": "color", "favour": "favor", "behaviour": "behavior", "organis": "organiz",
    "authoris": "authoriz", "cheque": "check", "catalogue": "catalog", "cancelled": "canceled",
    "licence": "license", "centre": "center", "analys": "analyz",
}
BRITISH_OK = {"analysis", "analyses"}


def copy_problems(text):
    """Return what breaks the copy rules in one piece of text a reviewer will see."""
    problems = []
    if "—" in text:
        problems.append("em dash")
    if "–" in text:
        problems.append("en dash")
    if ";" in text:
        problems.append("semicolon")
    if re.search(r"\bexceptions?\b", text, re.I):
        problems.append('says "exception", say "mismatch"')
    for word in re.findall(r"[A-Za-z]+", text):
        low = word.lower()
        if low in BRITISH_OK:
            continue
        for uk, us in BRITISH.items():
            if low.startswith(uk) or low == uk:
                problems.append(f'British spelling "{word}" ({us})')
    return problems


def check_copy(texts):
    bad = [(t, p) for t in texts for p in copy_problems(t)]
    if bad:
        raise RailError("Copy rules: " + " | ".join(f"{p} in {t!r}" for t, p in bad))


# ---------- 5. Secrets ----------
def mask(value):
    """Show that a key is set without showing it: first 4 characters and the length."""
    value = str(value or "")
    if not value:
        return "(not set)"
    return f"{value[:4]}... ({len(value)} characters)"


def redact(text, secrets):
    """Replace every secret value inside a piece of text, such as an error message, before it is shown."""
    out = str(text)
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, mask(s))
    return out
