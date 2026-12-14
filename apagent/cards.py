"""Text for the Slack cards. Step 4 posts these lines. Here they are plain strings so tests can read them.

A card has three lines at most: what's wrong and the amount, why, and the suggested action with the owner.
"""
from .match import OWNER_LABEL


def person(role, result, settings, mention=False):
    """Name a contact role as it reads on a card, such as "Luis, Procurement".
    mention=True: in Slack, a person with a Slack user ID becomes a real @mention, such as "<@U123>, Procurement"."""
    if role == "vendor":
        return f"{result.vendor_name} (vendor)"
    c = settings.contacts.get(role) or {}
    if mention and c.get("slack_user"):
        return f"<@{c['slack_user']}>, {c.get('role', role)}"
    return f"{c.get('name', role)}, {c.get('role', role)}"


def card_lines(finding, result, settings):
    action = finding.action
    if finding.owner:
        action = f"{action} · {OWNER_LABEL}: {person(finding.owner, result, settings)}"
    return [finding.what, finding.why, action]
