"""Load and check the settings the agent runs on.

Numbers are read by code, never by the model. A value that cannot be read stops the run
with a message that names the setting, so the agent never guesses a rule.
"""
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "settings.json"

RULE_FIELDS = {
    "price_tolerance_pct": "Price tolerance (%)",
    "quantity_tolerance_pct": "Quantity tolerance (%)",
    "receipt_wait_working_days": "Wait before flagging a missing receipt (working days)",
    "approval_limit_usd": "AP team approves up to (USD), AP lead above",  # "No limit": the AP team approves all
}
STEP_KEYS = ["1", "2", "3", "4", "5"]
CONTACT_ROLES = ["ap_team", "ap_lead", "procurement", "warehouse"]
OWNER_ROLES = CONTACT_ROLES + ["vendor"]
ROLE_LABELS = {"ap_team": "AP team", "ap_lead": "AP lead", "procurement": "Procurement", "warehouse": "Warehouse",
               "vendor": "Vendor"}

# Who owns each mismatch: (key, plain label in the Settings Doc, mismatch codes it covers)
MISMATCH_TYPES = [
    ("duplicate", "Duplicate invoice", ["DUPLICATE"]),
    ("vendor_unknown", "Vendor not in the vendor list", ["VENDOR_UNKNOWN"]),
    ("sender_not_on_record", "Sender not on record", ["SENDER_NOT_ON_RECORD"]),
    ("bank_details_changed", "Bank details changed", ["BANK_DETAILS_CHANGED"]),
    ("unreadable", "Unreadable or missing field", ["UNREADABLE"]),
    ("lines_dont_add_up", "Lines don't add up to the total", ["LINES_DONT_ADD_UP"]),
    ("po_closed", "PO is closed", ["PO_CLOSED"]),
    ("po_line_incomplete", "PO line has a blank field", ["PO_LINE_INCOMPLETE"]),
    ("receipt_incomplete", "Receipt row has a blank field", ["RECEIPT_INCOMPLETE"]),
    ("missing_po", "No PO, or PO not found", ["MISSING_PO"]),
    ("vendor_differs", "Wrong vendor on the PO", ["VENDOR_DIFFERS"]),
    ("line_not_on_po", "Item not on the PO", ["LINE_NOT_ON_PO"]),
    ("currency_differs", "Other currency", ["CURRENCY_DIFFERS"]),
    ("unit_differs", "Different unit", ["UNIT_DIFFERS"]),
    ("price_above", "Price above the PO", ["PRICE_ABOVE"]),
    ("price_below", "Price below the PO", ["PRICE_BELOW"]),
    ("over_po_qty", "Invoiced more than ordered", ["OVER_PO_QTY"]),
    ("over_receipt", "Received more than ordered", ["OVER_RECEIPT"]),
    ("no_receipt", "No receipt yet", ["NO_RECEIPT_WAITING", "NO_RECEIPT"]),
    ("short_receipt", "Short receipt", ["SHORT_RECEIPT_WAITING", "SHORT_RECEIPT"]),
]


NO_LIMIT = object()
NO_LIMIT_TEXT = "No limit"  # the launch plan: "Assumed: AP team can approve all"


def is_no_limit(raw):
    return str(raw).strip().lower().rstrip(".").startswith(("no limit", "none"))


def limit_text(value):
    """How the approval limit reads in the Settings Doc and in chat."""
    return NO_LIMIT_TEXT if value is None else str(value)


class SettingsError(ValueError):
    """A setting is missing or cannot be read. The run stops."""


@dataclass(frozen=True)
class Rules:
    price_tolerance_pct: Decimal
    quantity_tolerance_pct: Decimal
    receipt_wait_working_days: int
    approval_limit_usd: Decimal = None   # None: no limit, the AP team approves all


@dataclass(frozen=True)
class Settings:
    client_name: str
    currency: str
    steps: dict
    rules: Rules
    contacts: dict
    owners: dict = None   # mismatch code -> owner role key, from the "Mismatch | Owner" table


def _number(raw, label):
    text = str(raw).strip().replace(",", "").replace("$", "").replace("%", "").replace("USD", "").strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise SettingsError(f'"{label}" reads "{raw}", which is not a number. The run stopped.') from None
    if value < 0:
        raise SettingsError(f'"{label}" reads "{raw}". It cannot be negative. The run stopped.')
    return value


def parse(data):
    """Build Settings from a plain dict (from the JSON file now, the Google Doc later)."""
    rules_raw = data.get("rules") or {}
    values = {}
    for key, label in RULE_FIELDS.items():
        if key not in rules_raw or str(rules_raw[key]).strip() == "":
            raise SettingsError(f'"{label}" is missing. The run stopped.')
        if key == "approval_limit_usd" and is_no_limit(rules_raw[key]):
            values[key] = NO_LIMIT
            continue
        values[key] = _number(rules_raw[key], label)
    days = values["receipt_wait_working_days"]
    if values["approval_limit_usd"] is NO_LIMIT:
        values["approval_limit_usd"] = None
    if days != days.to_integral_value():
        raise SettingsError(f'"{RULE_FIELDS["receipt_wait_working_days"]}" must be a whole number of days. The run stopped.')

    steps = data.get("steps") or {}
    missing_steps = [k for k in STEP_KEYS if not str(steps.get(k, "")).strip()]
    if missing_steps:
        raise SettingsError(f"Step names are missing for step {', '.join(missing_steps)}. The run stopped.")

    contacts = data.get("contacts") or {}
    missing_roles = [r for r in CONTACT_ROLES if r not in contacts or not contacts[r].get("name")]
    if missing_roles:
        raise SettingsError(f"Contacts are missing for: {', '.join(missing_roles)}. The run stopped.")

    owners_raw = data.get("owners") or {}
    owners = {}
    for key, label, codes in MISMATCH_TYPES:
        role = str(owners_raw.get(key, "")).strip()
        if not role:
            raise SettingsError(f'No owner is set for "{label}". The run stopped.')
        if role not in OWNER_ROLES:
            raise SettingsError(f'The owner for "{label}" reads "{role}". '
                                f'Use one of: {", ".join(ROLE_LABELS.values())}. The run stopped.')
        for code in codes:
            owners[code] = role

    client = str(data.get("client_name", "")).strip()
    if not client:
        raise SettingsError("Client name is missing. The run stopped.")

    return Settings(
        client_name=client,
        currency=str(data.get("currency", "USD")).strip().upper(),
        steps={k: str(steps[k]).strip() for k in STEP_KEYS},
        rules=Rules(
            price_tolerance_pct=values["price_tolerance_pct"],
            quantity_tolerance_pct=values["quantity_tolerance_pct"],
            receipt_wait_working_days=int(days),
            approval_limit_usd=values["approval_limit_usd"],
        ),
        contacts=contacts,
        owners=owners,
    )


def load(path=DEFAULT_PATH):
    with open(path, encoding="utf-8") as fh:
        return parse(json.load(fh))
