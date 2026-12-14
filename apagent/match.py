"""Three-way match with fixed rules.

The model never does this arithmetic. Given the same invoices, POs, receipts, entries and
settings, this module returns the same result on every run.

Checks and suggested actions follow the launch plan's check table, word for word.
Match key: PO number plus line item (SKU).

Approval is not a check. Once all checks pass, the invoice goes to its approver in Slack:
the AP team up to the approval limit, the AP lead above it.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

# ---------- Launch plan check table, word for word. Change these when the plan changes. ----------
CHECKS = {
    0: "Duplicate or unknown sender",
    1: "Invoice usable",
    2: "PO and receipt usable and match",
    3: "Vendor and item (invoice vs PO)",
    4: "Price and currency (invoice vs PO)",
    5: "Quantity (invoice vs PO and receipt)",
}
OWNER_LABEL = "Owner"  # the slide's column header, used on Slack cards
ACTION_DUPLICATE = "Flag the invoice"
ACTION_SENDER = "Call the vendor on the number on record before any reply"
ACTION_INVOICE_USABLE = "Fill the field, or send a note requesting revised invoice"
ACTION_FIX_RECORD = "Ask owner to fix their record"
ACTION_LIKELY_PO = "Suggest the likely PO and ask owner to confirm"
ACTION_PRICE = "Ask owner which currency or price is correct"
ACTION_WAIT = "Wait {days} working days"          # slide: "Above received: wait 3 working days"
ACTION_ABOVE_ORDERED = "Ask owner whether the extra is accepted"  # slide: "Above ordered: ask owner"
# No likely PO to suggest (agreed Dec 11)
ACTION_NO_LIKELY_PO_VENDOR = "No likely PO found. Ask owner to confirm the vendor and PO"
ACTION_NO_LIKELY_PO = "No likely PO found. Ask owner to confirm the PO"

# Posting outcomes
READY = "ready_to_post"          # all checks pass, goes to its approver in Slack
WAITING = "waiting_for_receipt"  # only waiting on goods, rechecked daily
HELD = "held"
DUPLICATE = "held_duplicate"
REPLACED = "replaced_by_revision"  # an earlier copy the vendor replaced with a revised invoice the agent asked for

WAIT_CODES = {"NO_RECEIPT_WAITING", "SHORT_RECEIPT_WAITING"}
READY_LABEL = "Ready for approval"  # how a matched entry reads on the Entries tab

CENT = Decimal("0.01")


def d(value):
    return Decimal(str(value))


def usd(value):
    return f"${d(value).quantize(CENT, ROUND_HALF_UP):,.2f}"


def qty(value):
    v = d(value)
    return f"{v:,.0f}" if v == v.to_integral_value() else f"{v:,}"


@dataclass
class Finding:
    code: str
    check: int
    what: str            # what's wrong, short
    why: str             # one sentence on why
    action: str          # suggested action, the launch plan check table wording where a row covers the case
    owner: str = None    # contact role key, or "vendor"
    amount: Decimal = None
    draft_note: bool = False  # a note to the owner is drafted, sent on approval
    mismatch: bool = True     # False = passes with a note

    @property
    def check_name(self):
        return CHECKS[self.check]


@dataclass
class Result:
    invoice_number: str
    message_id: str
    vendor_id: str
    vendor_name: str
    po_number: str
    total: Decimal
    received_at: str
    approver: str = None      # contact role key: ap_team, or ap_lead above an approval limit if one is set
    findings: list = field(default_factory=list)
    proposed_po: str = None
    duplicate_of: dict = None
    replaces: dict = None     # for a revised copy: {"old_message_id", "requested_on"}

    @property
    def mismatches(self):
        return [f for f in self.findings if f.mismatch]

    @property
    def notes(self):
        return [f for f in self.findings if not f.mismatch]

    @property
    def posting(self):
        if "REPLACED" in self.codes:
            return REPLACED
        codes = {f.code for f in self.mismatches}
        if not codes:
            return READY
        if "DUPLICATE" in codes:
            return DUPLICATE
        if codes <= WAIT_CODES:
            return WAITING
        return HELD

    @property
    def codes(self):
        return {f.code for f in self.findings}


def lookalike_gap(sent, on_record):
    """How a sender address differs from the one on record, when it is one or two letters off:
    "one letter off the address on record (an "l" is missing)". None when the two are not that close."""
    a, b = sent.lower(), (on_record or "").lower()
    if "@" not in b or a == b:
        return None
    # edit distance, small strings only
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    n = prev[-1]
    if n > 2:
        return None
    how = ""
    if n == 1 and len(a) + 1 == len(b):
        i = next((k for k in range(len(a)) if a[k] != b[k]), len(a))
        how = f' (an "{b[i]}" is missing)'
    elif n == 1 and len(a) == len(b) + 1:
        i = next((k for k in range(len(b)) if a[k] != b[k]), len(b))
        how = f' (an extra "{a[i]}")'
    elif n == 1:
        i = next(k for k in range(len(a)) if a[k] != b[k])
        how = f' ("{a[i]}" in place of "{b[i]}")'
    return f"{'one letter' if n == 1 else 'two letters'} off the address on record{how}"


def working_days_between(start, end):
    """Working days after `start` up to and including `end`. Weekends excluded, no holiday calendar yet."""
    days, cur = 0, start
    while cur < end:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            days += 1
    return days


def _norm(text):
    return "".join(ch for ch in str(text or "").upper() if ch.isalnum())


class Matcher:
    def __init__(self, settings, vendors, pos, receipts, entries, as_of):
        self.s = settings
        self.r = settings.rules
        self.as_of = as_of if isinstance(as_of, date) else date.fromisoformat(as_of)
        self.vendors = {v["vendor_id"]: v for v in vendors}
        self.vendor_by_name = {_norm(v["name"]): v for v in vendors}
        self.vendor_by_email = {v["email"].lower(): v for v in vendors if v.get("email")}
        self.pos = {p["po_number"]: p for p in pos}
        self.receipts = receipts
        self.entries = list(entries)
        self._prime(set())

    def _prime(self, batch_message_ids):
        """Load what is already on record. Entries written from emails in this batch are left out,
        so a rerun never counts an invoice against itself."""
        self.seen_keys = {}            # duplicate key -> list of records (entries, earlier invoices this run)
        self.invoiced_qty = {}         # (po, line_no) -> qty invoiced to date
        for e in self.entries:
            if e.get("source_message_id") in batch_message_ids:
                continue
            self.seen_keys.setdefault((e["vendor_id"], _norm(e["invoice_number"])), []).append(e)
            if not _counts_toward_invoiced(e):
                continue  # a held invoice will not post as it is, so its quantities are not billed yet
            for ln in e.get("lines", []):
                k = (e["po_number"], ln["po_line"])
                self.invoiced_qty[k] = self.invoiced_qty.get(k, Decimal(0)) + d(ln["qty"])

    # ---------- lookups ----------
    @staticmethod
    def _sender(inv):
        """The sender's address in lower case, or "" when the email carries none. Reads "Name <addr>" and a bare
        "addr" alike, so a lookalike sent without a display name is still checked."""
        from email.utils import parseaddr
        addr = parseaddr((inv.get("email") or {}).get("from", "") or "")[1].strip().lower()
        return addr if "@" in addr else ""

    def _vendor_for(self, inv):
        addr = self._sender(inv)
        if addr in self.vendor_by_email:
            return self.vendor_by_email[addr]
        return self.vendor_by_name.get(_norm(inv.get("vendor_name")))

    def _sender_not_on_record(self, inv, vendor):
        """A known vendor's name from an address that is not that vendor's address on record: (from, on record).
        None when the address is on record, or when the email has no sender address (local seed rows)."""
        addr = self._sender(inv)
        if not addr or not vendor or addr in self.vendor_by_email:
            return None
        on_record = (vendor.get("email") or "").lower()
        return (addr, on_record or "no address") if addr != on_record else None

    @staticmethod
    def _account_digits(text):
        return "".join(ch for ch in str(text or "") if ch.isdigit())[-4:]

    def _bank_changed(self, inv, vendor):
        """The invoice asks for payment to an account that is not the vendor's account on record: (invoice, on record).
        None when the invoice prints no account, or the last four digits match."""
        printed = (inv.get("bank_account") or "").strip()
        if not printed or not vendor:
            return None
        on_record = (vendor.get("bank_account") or "").strip()
        if on_record and self._account_digits(printed) == self._account_digits(on_record):
            return None
        digits = self._account_digits(printed)
        return (f"****{digits}" if digits else printed), on_record or "none"   # shown as an account ending

    def _receipts_for(self, po_number, line_no):
        """Receipt rows for one PO line, split into usable rows (dated up to the run date) and incomplete rows."""
        usable, incomplete = [], []
        for r in self.receipts:
            if r.get("po_number") != po_number or r.get("line_no") != line_no:
                continue
            when = _iso_date(r.get("date_received"))
            blank = [label for label, ok in (("quantity", r.get("qty_received") not in (None, "")), ("date", when))
                     if not ok]
            if blank:
                incomplete.append((r, blank))
            elif when <= self.as_of:
                usable.append(r)
        return usable, incomplete

    def _po_line(self, po, sku):
        for ln in po["lines"]:
            if _norm(ln["sku"]) == _norm(sku):
                return ln
        return None

    def _likely_pos(self, vendor_id, lines, exclude=None):
        """Open POs from this vendor that carry every item on the invoice."""
        return [p for p in self.pos.values()
                if p["vendor_id"] == vendor_id and p["status"] == "open" and p["po_number"] != exclude
                and all(self._po_line(p, ln["sku"]) for ln in lines)]

    # ---------- the match ----------
    def match_all(self, invoices):
        ordered = sorted(invoices, key=lambda i: i.get("email", {}).get("received_at", ""))
        batch = {i.get("message_id") for i in ordered}
        self._prime(batch)
        self._plan_revisions(ordered)
        results = [self.match(inv) for inv in ordered]
        self._apply_owners(results)
        # Duplicate: flag both copies. When the earlier copy came in this same batch, it is held too.
        by_message = {r.message_id: r for r in results}
        for r in results:
            first = by_message.get((r.duplicate_of or {}).get("source_message_id")) if r.duplicate_of else None
            if first is not None and first is not r and "DUPLICATE" not in first.codes:
                first.findings.append(Finding(
                    "DUPLICATE", 0, f"Invoice {first.invoice_number} arrived again in a later email",
                    "Same vendor and invoice number as a later email in this run.",
                    ACTION_DUPLICATE, owner="ap_team", amount=first.total))
        self._apply_owners(results)
        return results

    def _apply_owners(self, results):
        """The Settings Doc's "Mismatch | Owner" table decides who owns each mismatch. The code's default stands
        only when the settings carry no table (older tests build settings by hand)."""
        owners = getattr(self.s, "owners", None) or {}
        for r in results:
            for f in r.findings:
                if f.mismatch and f.code in owners:
                    f.owner = owners[f.code]

    def _plan_revisions(self, ordered):
        """Revised invoices the agent asked for.

        When the agent emailed a vendor for a revised invoice (the entry has "revision_requested_on"), the first
        later email with the same vendor and invoice number, received on or after that day, is the revised copy.
        It is checked in full and replaces the earlier copy, which is logged but no longer entered.
        Without a request, the same number is a plain duplicate. One revised copy per request: a further copy
        is a duplicate again.
        """
        self.replaced = {}      # earlier copy's message ID -> revised copy's message ID
        self.revision_for = {}  # revised copy's message ID -> {"old_message_id", "requested_on"}
        for e in self.entries:
            asked = _iso_date(e.get("revision_requested_on"))
            if e.get("replaces_message_id"):  # replaced on an earlier run, posted or not: keep it that way
                self.replaced[e["replaces_message_id"]] = e.get("source_message_id")
                self.revision_for[e.get("source_message_id")] = {
                    "old_message_id": e["replaces_message_id"], "requested_on": asked and asked.isoformat()}
                continue
            if not asked or e.get("status") == "posted":
                continue
            k = (e["vendor_id"], _norm(e["invoice_number"]))
            for inv in ordered:
                v = self._vendor_for(inv)
                received = _iso_date(inv.get("email", {}).get("received_at"))
                if (v and inv.get("invoice_number") and (v["vendor_id"], _norm(inv["invoice_number"])) == k
                        and inv.get("message_id") != e.get("source_message_id") and received and received >= asked):
                    self.replaced[e.get("source_message_id")] = inv["message_id"]
                    self.revision_for[inv["message_id"]] = {
                        "old_message_id": e.get("source_message_id"), "requested_on": asked.isoformat()}
                    break

    def match(self, inv):
        vendor = self._vendor_for(inv)
        total = d(inv.get("total") or 0)
        res = Result(
            invoice_number=inv.get("invoice_number") or "(unread)",
            message_id=inv.get("message_id"),
            vendor_id=vendor["vendor_id"] if vendor else None,
            vendor_name=vendor["name"] if vendor else (inv.get("vendor_name") or "Unknown vendor"),
            po_number=inv.get("po_number"),
            total=total,
            received_at=inv.get("email", {}).get("received_at", ""),
            approver=("ap_team" if self.r.approval_limit_usd is None or total <= self.r.approval_limit_usd
                      else "ap_lead"),
        )

        # Sender check (Invoice usable): a known vendor's name from an address not on record. Held, never ready in
        # this run. No note is drafted and the agent never writes to that address. Every other check still runs.
        lookalike = self._sender_not_on_record(inv, vendor)
        if lookalike:
            sent, on_record = lookalike
            off = lookalike_gap(sent, on_record)
            what = (f"Lookalike sender, {off}" if off else f"Sender address is not on record for {vendor['name']}")
            res.findings.append(Finding(
                "SENDER_NOT_ON_RECORD", 0, what, f"Came from {sent}. On record: {on_record}.",
                ACTION_SENDER, owner="ap_team"))

        # Bank details check (Invoice usable): payment asked to an account not on the vendor record, a phishing
        # signal (launch plan). Held for the AP team, who check with the vendor by phone. No note is drafted.
        bank = self._bank_changed(inv, vendor)
        if bank:
            res.findings.append(Finding(
                "BANK_DETAILS_CHANGED", 0, f"Bank details differ from the vendor record for {vendor['name']}",
                f"Invoice asks for payment to account {bank[0]}. On record: {bank[1]}.",
                ACTION_SENDER, owner="ap_team"))

        # A revised invoice the agent asked for replaces the earlier copy (see _plan_revisions).
        mid = inv.get("message_id")
        if mid in getattr(self, "replaced", {}):
            res.findings.append(Finding(
                "REPLACED", 0, f"Replaced by a revised copy of {res.invoice_number}",
                "The vendor sent the revised invoice the agent asked for. This earlier copy is logged, not entered.",
                "Nothing to do", mismatch=False))
            return res
        revision = getattr(self, "revision_for", {}).get(mid)
        if revision and vendor and inv.get("invoice_number"):
            res.replaces = revision
            when = _iso_date(revision.get("requested_on"))
            asked = f"requested {_short_date(when.isoformat())}" if when else "requested by the agent"
            res.findings.append(Finding(
                "REVISED_COPY", 0, f"Revised copy of {inv['invoice_number']}, {asked}",
                f"Same number as an earlier copy. The agent asked {res.vendor_name} for a revised invoice, "
                f"so this copy replaces it and goes through every check.",
                "Check it in full as the replacement", mismatch=False))
            key = (vendor["vendor_id"], _norm(inv["invoice_number"]))
            self.seen_keys[key] = [{**inv, "vendor_id": vendor["vendor_id"], "source_message_id": mid}]

        # Duplicate: same vendor and invoice number, already posted or queued, from a different email.
        elif vendor and inv.get("invoice_number"):
            key = (vendor["vendor_id"], _norm(inv["invoice_number"]))
            others = [r for r in self.seen_keys.get(key, []) if r.get("source_message_id") != inv.get("message_id")]
            earlier = others[0] if others else None
            if earlier:
                when = earlier.get("posted_on")
                if earlier.get("status") == "posted":
                    status = f"posted on {_short_date(when)}" if _iso_date(when) else "already posted"
                else:
                    status = "already in the queue"
                res.duplicate_of = earlier
                res.findings.append(Finding(
                    "DUPLICATE", 0, f"Duplicate of invoice {inv['invoice_number']} {status}",
                    f"Same vendor and invoice number as an invoice {status}.",
                    ACTION_DUPLICATE, owner="ap_team", amount=res.total))
                return res
            self.seen_keys.setdefault(key, []).append(
                {**inv, "vendor_id": vendor["vendor_id"], "source_message_id": inv.get("message_id")})

        # Invoice usable
        if not vendor:
            res.findings.append(Finding(
                "VENDOR_UNKNOWN", 0, "Vendor not in the vendor list",
                "The sender and vendor name match no vendor on record.",
                ACTION_DUPLICATE, owner="ap_team"))
            return res
        missing = [label for f, label in (("invoice_number", "invoice number"), ("invoice_date", "invoice date"),
                                          ("total", "total"), ("currency", "currency")) if not inv.get(f)]
        lines = inv.get("lines") or []
        if not lines or any(not ln.get("sku") or ln.get("qty") in (None, "") or ln.get("unit_price") in (None, "") for ln in lines):
            missing.append("line items")
        if missing:
            res.findings.append(Finding(
                "UNREADABLE", 1, f"{' and '.join(missing).capitalize()} {'is' if len(missing) == 1 else 'are'} missing",
                f"We need {'it' if len(missing) == 1 else 'them'} to enter the invoice.",
                ACTION_INVOICE_USABLE, owner="vendor", draft_note=True))
            return res
        line_sum = sum((d(ln["qty"]) * d(ln["unit_price"])).quantize(CENT, ROUND_HALF_UP) for ln in lines)
        if abs(line_sum - res.total) > CENT:
            res.findings.append(Finding(
                "LINES_DONT_ADD_UP", 1, f"Lines add up to {usd(line_sum)}, total says {usd(res.total)}",
                "The invoice total does not equal the sum of its lines.",
                ACTION_INVOICE_USABLE, owner="vendor", amount=abs(line_sum - res.total), draft_note=True))
            return res

        # Vendor and item: find the PO. Where it is missing or from another vendor, suggest the likely PO.
        po = self.pos.get(inv.get("po_number") or "")
        if not po:
            likely = self._likely_pos(vendor["vendor_id"], lines)
            label = "No PO number on the invoice" if not inv.get("po_number") else f"PO {inv['po_number']} is not in the PO list"
            if len(likely) == 1:
                po = likely[0]
                res.proposed_po = po["po_number"]
                res.findings.append(Finding(
                    "MISSING_PO", 3, f"{label}",
                    f"{po['po_number']} is the only open {vendor['name']} PO with these items.",
                    ACTION_LIKELY_PO, owner="procurement", amount=res.total, draft_note=True))
            else:
                res.findings.append(Finding(
                    "MISSING_PO", 3, label,
                    f"{len(likely)} open POs from this vendor fit, so the agent cannot pick one.",
                    ACTION_NO_LIKELY_PO, owner="procurement", amount=res.total, draft_note=True))
                return res
        elif po["vendor_id"] != vendor["vendor_id"]:
            po_vendor = self.vendors.get(po["vendor_id"], {}).get("name", po["vendor_id"])
            likely = self._likely_pos(vendor["vendor_id"], lines)
            what = f"{po['po_number']} belongs to {po_vendor}, not {vendor['name']}"
            if len(likely) == 1:
                res.findings.append(Finding(
                    "VENDOR_DIFFERS", 3, f"{what}",
                    f"{likely[0]['po_number']} is the only open {vendor['name']} PO with these items.",
                    ACTION_LIKELY_PO, owner="procurement", amount=res.total, draft_note=True))
                res.proposed_po = likely[0]["po_number"]
                po = likely[0]
            else:
                res.po_number = po["po_number"]
                res.findings.append(Finding(
                    "VENDOR_DIFFERS", 3, what,
                    "The vendor on the invoice differs from the vendor on the PO.",
                    ACTION_NO_LIKELY_PO_VENDOR, owner="procurement", amount=res.total, draft_note=True))
                return res
        res.po_number = po["po_number"]

        # PO and receipt usable
        if po["status"] != "open":
            res.findings.append(Finding(
                "PO_CLOSED", 2, f"{po['po_number']} is {po['status']}",
                "An invoice cannot be matched to a closed PO.",
                ACTION_FIX_RECORD, owner="procurement", amount=res.total))
            return res

        # Price and currency: the invoice currency must match the PO (set from the vendor record).
        currency = inv["currency"].upper()
        po_currency = (po.get("currency") or vendor.get("currency") or "").upper()
        if currency != po_currency:
            res.findings.append(Finding(
                "CURRENCY_DIFFERS", 4, f"Invoice in {currency}, {po['po_number']} is in {po_currency}",
                "The invoice currency must match the PO, which takes it from the vendor record.",
                ACTION_PRICE, owner="procurement", amount=res.total, draft_note=True))
            return res

        for ln in lines:
            self._match_line(res, inv, po, ln)
        return res

    def _match_line(self, res, inv, po, ln):
        po_line = self._po_line(po, ln["sku"])
        if not po_line:
            # Vendor and item: the item is not on this PO.
            likely = self._likely_pos(res.vendor_id, inv["lines"], exclude=po["po_number"])
            if len(likely) == 1:
                res.proposed_po = likely[0]["po_number"]
                res.findings.append(Finding(
                    "LINE_NOT_ON_PO", 3, f"{ln['description']} is not on {po['po_number']}",
                    f"{likely[0]['po_number']} is the only open {res.vendor_name} PO with these items.",
                    ACTION_LIKELY_PO, owner="procurement",
                    amount=d(ln["amount"]) if ln.get("amount") else None, draft_note=True))
            else:
                res.findings.append(Finding(
                    "LINE_NOT_ON_PO", 3, f"{ln['description']} is not on {po['po_number']}",
                    "The invoice bills an item the PO does not cover.",
                    ACTION_NO_LIKELY_PO, owner="procurement",
                    amount=d(ln["amount"]) if ln.get("amount") else None, draft_note=True))
            return
        if po_line.get("unit_price") in (None, "") or po_line.get("qty") in (None, ""):
            # PO and receipt usable: blank fields on the PO line.
            res.findings.append(Finding(
                "PO_LINE_INCOMPLETE", 2, f"{po['po_number']} line {po_line['line_no']} has no price or quantity",
                "The PO line is incomplete, so it cannot be matched.",
                ACTION_FIX_RECORD, owner="procurement"))
            return

        rows, incomplete = self._receipts_for(po["po_number"], po_line["line_no"])
        if incomplete:
            # PO and receipt usable: blank fields on a receipt row.
            r, blank = incomplete[0]
            res.findings.append(Finding(
                "RECEIPT_INCOMPLETE", 2,
                f"Receipt {r.get('receipt_id') or '(no ID)'} for {po['po_number']} line {po_line['line_no']} has no {' or '.join(blank)}",
                "A receipt row with blank fields cannot be counted.",
                ACTION_FIX_RECORD, owner="warehouse"))
            return

        inv_qty, inv_price = d(ln["qty"]), d(ln["unit_price"])
        po_qty, po_price = d(po_line["qty"]), d(po_line["unit_price"])
        key = (po["po_number"], po_line["line_no"])

        # Price and currency (and unit)
        if str(ln.get("unit", "")).upper() != str(po_line.get("unit", "")).upper():
            res.findings.append(Finding(
                "UNIT_DIFFERS", 4, f"Billed per {ln.get('unit')}, PO is per {po_line.get('unit')}",
                "Different units cannot be compared without a written conversion rule.",
                "Ask procurement to confirm the unit", owner="procurement"))
            return
        po_value = (po_price * inv_qty).quantize(CENT, ROUND_HALF_UP)
        inv_value = (inv_price * inv_qty).quantize(CENT, ROUND_HALF_UP)
        variance = inv_value - po_value
        tolerance = (po_value * self.r.price_tolerance_pct / 100).quantize(CENT, ROUND_HALF_UP)
        pct = (variance / po_value * 100).quantize(Decimal("0.1"), ROUND_HALF_UP) if po_value else Decimal(0)
        if variance > tolerance:
            res.findings.append(Finding(
                "PRICE_ABOVE", 4, f"Price {usd(inv_price)} vs PO {usd(po_price)}, {usd(variance)} over",
                f"{pct}% above the PO, outside the {self.r.price_tolerance_pct}% tolerance.",
                ACTION_PRICE, owner="procurement", amount=variance, draft_note=True))
        elif variance > 0:
            res.findings.append(Finding(
                "PRICE_INSIDE_TOLERANCE", 4, f"{usd(variance)} above the PO, inside tolerance",
                f"{pct}% above the PO, inside the {self.r.price_tolerance_pct}% tolerance.",
                "Pass at the invoice amount and log the difference", amount=variance, mismatch=False))
        elif -variance > tolerance:
            res.findings.append(Finding(
                "PRICE_BELOW", 4, f"Price {usd(inv_price)} vs PO {usd(po_price)}, {usd(-variance)} under",
                f"{-pct}% below the PO, outside the {self.r.price_tolerance_pct}% tolerance.",
                ACTION_PRICE, owner="procurement", amount=-variance, draft_note=True))
        elif variance < 0:
            res.findings.append(Finding(
                "PRICE_BELOW_INSIDE_TOLERANCE", 4, f"{usd(-variance)} below the PO, inside tolerance",
                f"{-pct}% below the PO, inside the {self.r.price_tolerance_pct}% tolerance.",
                "Pass at the invoice price and log the difference", amount=-variance, mismatch=False))

        # Quantity: totals to date on the PO line.
        qty_tol = po_qty * self.r.quantity_tolerance_pct / 100
        before = self.invoiced_qty.get(key, Decimal(0))
        invoiced_to_date = before + inv_qty
        self.invoiced_qty[key] = invoiced_to_date
        if invoiced_to_date > po_qty + qty_tol:
            res.findings.append(Finding(
                "OVER_PO_QTY", 5, f"Invoiced {qty(invoiced_to_date)} to date, PO is for {qty(po_qty)}",
                "More has been billed than the PO covers.",
                ACTION_ABOVE_ORDERED, owner="procurement",
                amount=((invoiced_to_date - po_qty) * inv_price).quantize(CENT), draft_note=True))

        received = sum((d(r["qty_received"]) for r in rows), Decimal(0))
        if received > po_qty + qty_tol:
            res.findings.append(Finding(
                "OVER_RECEIPT", 5, f"Received {qty(received)}, PO is for {qty(po_qty)}",
                "The warehouse received more than the PO quantity.",
                "Ask procurement whether the extra is accepted", owner="procurement"))

        # Above received: wait the set number of working days, rechecking daily, then ask the owner.
        arrived = date.fromisoformat(res.received_at[:10]) if res.received_at else self.as_of
        elapsed = working_days_between(arrived, self.as_of)
        wait = self.r.receipt_wait_working_days
        if received == 0:
            if elapsed < wait:
                res.findings.append(Finding(
                    "NO_RECEIPT_WAITING", 5, f"No goods receipt yet, day {elapsed + 1} of {wait}",
                    f"Nothing received on {po['po_number']} yet. The agent rechecks daily.",
                    ACTION_WAIT.format(days=wait), owner="warehouse", amount=inv_value))
            else:
                res.findings.append(Finding(
                    "NO_RECEIPT", 5, f"No goods receipt after {elapsed} working days",
                    f"Nothing received on {po['po_number']} since the invoice arrived.",
                    "Ask owner whether the goods arrived", owner="warehouse",
                    amount=inv_value, draft_note=True))
            return
        short = invoiced_to_date - received
        if short > qty_tol:
            not_received = (short * inv_price).quantize(CENT)
            billed = f"Billed {qty(invoiced_to_date)}, received {qty(received)}, {usd(not_received)} not received"
            if elapsed < wait:
                res.findings.append(Finding(
                    "SHORT_RECEIPT_WAITING", 5, f"{billed}, day {elapsed + 1} of {wait}",
                    f"{qty(short)} of {qty(invoiced_to_date)} billed have not been received. The agent rechecks daily.",
                    ACTION_WAIT.format(days=wait), owner="procurement", amount=not_received))
            else:
                res.findings.append(Finding(
                    "SHORT_RECEIPT", 5, f"{billed} after {elapsed} working days",
                    f"{qty(short)} of {qty(invoiced_to_date)} billed have not been received.",
                    "Ask owner when the rest arrives", owner="procurement",
                    amount=not_received, draft_note=True))
            return
        if invoiced_to_date < received:
            res.findings.append(Finding(
                "PARTIAL_INVOICE", 5,
                f"Invoice covers {qty(invoiced_to_date)} of the {qty(received)} units received, the rest stays open on the PO",
                "The rest stays open on the PO for a later invoice.",
                "Pass. The rest stays open on the PO", mismatch=False))
        if len(rows) > 1:
            res.findings.append(Finding(
                "SEVERAL_RECEIPTS", 5, f"{len(rows)} receipts add up to {qty(received)}",
                "Receipts on one PO line are added up before the match.",
                "Pass. Receipts added up", mismatch=False))


def _iso_date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value not in (None, "") else None
    except ValueError:
        return None


def _counts_toward_invoiced(entry):
    """Posted entries, and entries that matched and wait only for approval, count as billed on the PO line."""
    return entry.get("status") == "posted" or entry.get("match_result") == READY_LABEL or "match_result" not in entry


def _short_date(iso):
    dt = date.fromisoformat(iso)
    return f"{dt.strftime('%b')} {dt.day}"


def tally(received, results):
    """One summary line: received, logged, matched, needing action, and earlier copies a revised invoice replaced."""
    ready = sum(r.posting == READY for r in results)
    replaced = sum(r.posting == REPLACED for r in results)
    line = (f"{received} invoices received · {len(results)} logged · {ready} matched · "
            f"{len(results) - ready - replaced} need action")
    if replaced:
        line += f" · {replaced} replaced by a revised copy"
    return line
