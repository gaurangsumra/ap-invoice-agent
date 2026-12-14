"""The Settings Google Doc: what the AP lead is most likely to change, in plain words.

The Doc has four tables, found by their header row, in any order:
  Setting | Value              client name and currency
  Rule | Assumed value       the numbers the match uses
  Step | Name                the five step names
  Role | Name | Email | Slack channel | Slack user ID     the contacts. The approver's Slack user ID decides who may approve
  Mismatch | Owner           who owns each kind of mismatch. Type a role (Procurement) or a contact's name (Luis)

Code reads the tables. The model never reads a rule. A value that cannot be read stops the run and names it.
"""
import html

from . import settings as settings_mod

INTRO = ("Every value here is a working assumption for Halbrook's AP lead to confirm. "
         "The agent reads this Doc at the start of every run. Change a value, run again, and the result follows.")
CLIENT_FIELDS = {"client_name": "Client name", "currency": "Currency"}
ROLE_LABELS = {"ap_team": "AP team", "ap_lead": "AP lead", "procurement": "Procurement", "warehouse": "Warehouse"}

HEAD_SETTING = ["setting", "value"]
HEAD_RULE = ["rule", "assumed value"]
HEAD_STEP = ["step", "name"]
HEAD_OWNER = ["role", "name", "email", "slack channel"]
HEAD_MISMATCH = ["mismatch", "owner"]


def tables_for(data):
    """Settings dict (as in config/settings.json) -> the four tables, as lists of rows."""
    return [
        [["Setting", "Value"]] + [[label, str(data.get(f, ""))] for f, label in CLIENT_FIELDS.items()],
        [["Rule", "Assumed value"]] + [[label, str(data["rules"][f])] for f, label in settings_mod.RULE_FIELDS.items()],
        [["Step", "Name"]] + [[k, data["steps"][k]] for k in settings_mod.STEP_KEYS],
        [["Role", "Name", "Email", "Slack channel", "Slack user ID"]] + [
            [ROLE_LABELS[r], data["contacts"][r].get("name", ""), data["contacts"][r].get("email", ""),
             data["contacts"][r].get("channel", ""), data["contacts"][r].get("slack_user", "")]
            for r in settings_mod.CONTACT_ROLES],
        [["Mismatch", "Owner"]] + [[label, settings_mod.ROLE_LABELS[data["owners"][key]]]
                                   for key, label, _ in settings_mod.MISMATCH_TYPES],
    ]


def to_html(data):
    """The Doc as HTML. Drive turns it into a Google Doc on upload, tables included."""
    parts = [f"<h1>{html.escape(data['client_name'])} AP Agent settings</h1>", f"<p>{html.escape(INTRO)}</p>"]
    titles = ["Client", "Rules", "Steps", "Contacts", "Who owns each mismatch"]
    for title, table in zip(titles, tables_for(data)):
        parts.append(f"<h2>{title}</h2><table border='1'>")
        for i, row in enumerate(table):
            tag = "th" if i == 0 else "td"
            parts.append("<tr>" + "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in row) + "</tr>")
        parts.append("</table>")
    return "<html><body>" + "".join(parts) + "</body></html>"


def tables_from_docs_json(doc):
    """Google Docs API document JSON -> list of tables, each a list of rows of cell text."""
    out = []
    for el in doc.get("body", {}).get("content", []):
        table = el.get("table")
        if not table:
            continue
        rows = []
        for tr in table.get("tableRows", []):
            row = []
            for cell in tr.get("tableCells", []):
                text = "".join(run.get("textRun", {}).get("content", "")
                               for para in cell.get("content", [])
                               for run in para.get("paragraph", {}).get("elements", []))
                row.append(text.strip())
            rows.append(row)
        out.append(rows)
    return out


def _find(tables, head):
    for t in tables:
        if t and [c.strip().lower() for c in t[0]][:len(head)] == head:
            return t
    raise settings_mod.SettingsError(
        f'The Settings Doc has no table headed "{" | ".join(h.capitalize() for h in head)}". The run stopped.')


def _by_label(table, labels, what):
    rows = {r[0].strip().lower(): (r[1] if len(r) > 1 else "") for r in table[1:] if r and r[0].strip()}
    out = {}
    for field, label in labels.items():
        if label.lower() not in rows:
            raise settings_mod.SettingsError(f'The {what} table in the Settings Doc has no "{label}" row. The run stopped.')
        out[field] = rows[label.lower()]
    return out


def contacts_from_tables(tables):
    """Only the Owners table (names, emails, channels, Slack IDs). Reading it does not depend on any other table, so a
    reset can keep the Slack IDs even when the Doc is missing a row a newer version of the agent expects."""
    owners_table = _find(tables, HEAD_OWNER)
    by_role = {r[0].strip().lower(): r for r in owners_table[1:] if r and r[0].strip()}
    contacts = {}
    for role, label in ROLE_LABELS.items():
        r = by_role.get(label.lower())
        if not r:
            raise settings_mod.SettingsError(f'The Owners table in the Settings Doc has no "{label}" row. The run stopped.')
        r = list(r) + [""] * 5
        contacts[role] = {"name": r[1].strip(), "role": label, "email": r[2].strip(), "channel": r[3].strip(),
                          "slack_user": r[4].strip()}
    return contacts


def data_from_tables(tables):
    """The four tables -> a settings dict that settings.parse() checks."""
    client = _by_label(_find(tables, HEAD_SETTING), CLIENT_FIELDS, "Client")
    rules = _by_label(_find(tables, HEAD_RULE), settings_mod.RULE_FIELDS, "Rules")
    steps = _by_label(_find(tables, HEAD_STEP), {k: k for k in settings_mod.STEP_KEYS}, "Steps")
    contacts = contacts_from_tables(tables)
    owners = _owners(_find(tables, HEAD_MISMATCH), contacts)
    return {**client, "rules": rules, "steps": steps, "contacts": contacts, "owners": owners}


def _owners(table, contacts):
    """Owner cells -> role keys. A role label (Procurement) or a contact's name (Luis) both work."""
    by_word = {label.lower(): key for key, label in settings_mod.ROLE_LABELS.items()}
    by_word.update({c["name"].strip().lower(): role for role, c in contacts.items() if c.get("name")})
    rows = {r[0].strip().lower(): (r[1] if len(r) > 1 else "").strip() for r in table[1:] if r and r[0].strip()}
    out = {}
    for key, label, _ in settings_mod.MISMATCH_TYPES:
        if label.lower() not in rows:
            raise settings_mod.SettingsError(f'The Mismatch owners table in the Settings Doc has no "{label}" row. '
                                             f"The run stopped.")
        word = rows[label.lower()]
        if word.lower() not in by_word:
            names = ", ".join(list(settings_mod.ROLE_LABELS.values()) + [c["name"] for c in contacts.values()])
            raise settings_mod.SettingsError(f'The owner for "{label}" reads "{word}". Use one of: {names}. '
                                             f"The run stopped.")
        out[key] = by_word[word.lower()]
    return out


def parse_tables(tables):
    return settings_mod.parse(data_from_tables(tables))
