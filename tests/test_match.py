"""Answer key for the match. Each dummy invoice has one expected result.

Run from prototype/:  python3 -m unittest discover -s tests -v
"""
import copy
import dataclasses
import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, settings as settings_mod  # noqa: E402
from apagent.cards import card_lines  # noqa: E402
from apagent.match import (CHECKS, DUPLICATE, HELD, READY, WAITING,  # noqa: E402
                           Matcher, working_days_between)

AS_OF = "2026-12-11"

# invoice -> (posting outcome, codes found). Case labels match working notes 3A.
ANSWER_KEY = {
    # clean
    "QF-2291": (READY, set()),
    "MB-7713": (READY, set()),
    "FP-5520": (READY, set()),
    "LE-0918": (READY, set()),
    "PG-3307": (READY, set()),
    # passes with a note
    "TH-4410": (READY, {"PRICE_BELOW_INSIDE_TOLERANCE"}),  # 3.2
    "BS-1182": (READY, {"PRICE_INSIDE_TOLERANCE"}),       # 3.3
    "QF-2304": (READY, set()),                            # bills all 5,000 received
    "MB-7720": (READY, {"SEVERAL_RECEIPTS"}),             # 4.4
    # next step
    "PG-3290": (DUPLICATE, {"DUPLICATE"}),                # 1.2
    "FP-5534": (HELD, {"MISSING_PO"}),                    # 2.1, proposes PO-10410
    "TH-4422": (HELD, {"PRICE_ABOVE"}),                   # 3.1
    "LE-0931": (HELD, {"NO_RECEIPT"}),                    # 4.1, arrived Dec 3, past the 3 working days
    "BS-1195": (HELD, {"SHORT_RECEIPT"}),                 # 4.2, arrived Dec 2, past the 3 working days
    "MB-7735": (READY, set()),                            # $12,480 goes to the AP lead
    # flag only
    "QF-2311": (HELD, {"PO_CLOSED"}),                     # 1.5
    "PG-3315": (HELD, {"VENDOR_DIFFERS"}),                # 2.2
    # two checks on one card
    "TH-4430": (HELD, {"PRICE_ABOVE", "SHORT_RECEIPT"}),
    # the vendor must send a revised invoice: date missing on the page
    "LE-0944": (HELD, {"UNREADABLE"}),
    # a known vendor's name from an address one letter off the one on record
    "FP-5541": (HELD, {"SENDER_NOT_ON_RECORD", "BANK_DETAILS_CHANGED"}),
}


def run(as_of=AS_OF, data=None, **rule_overrides):
    s = settings_mod.load()
    if rule_overrides:
        s = dataclasses.replace(s, rules=dataclasses.replace(s.rules, **rule_overrides))
    data = data or data_io.load_seed()
    m = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], as_of)
    return {r.invoice_number: r for r in m.match_all(data["invoices"])}


class AnswerKey(unittest.TestCase):
    def test_every_invoice_matches_the_answer_key(self):
        results = run()
        self.assertEqual(set(results), set(ANSWER_KEY), "every invoice received is logged once")
        for number, (posting, codes) in ANSWER_KEY.items():
            with self.subTest(invoice=number):
                self.assertEqual(results[number].posting, posting)
                self.assertEqual(results[number].codes, codes)

    def test_same_answer_every_run(self):
        first = {k: (v.posting, v.codes) for k, v in run().items()}
        second = {k: (v.posting, v.codes) for k, v in run().items()}
        self.assertEqual(first, second)

    def test_missing_po_proposes_the_only_open_po_that_fits(self):
        self.assertEqual(run()["FP-5534"].proposed_po, "PO-10410")

    def test_short_receipt_amounts(self):
        f = run()["BS-1195"].mismatches[0]
        self.assertEqual(f.amount, Decimal("540.00"))  # 10 of 100 bars at $54.00
        self.assertEqual(f.owner, "procurement")

    def test_short_receipt_is_flagged_after_three_working_days(self):
        r = run(as_of="2026-12-16")["BS-1195"]
        self.assertEqual((r.posting, r.codes), (HELD, {"SHORT_RECEIPT"}))
        self.assertTrue(r.mismatches[0].draft_note)

    def test_approver_is_ap_team_up_to_the_limit_and_ap_lead_above(self):
        results = run(approval_limit_usd=Decimal("10000"))  # slide 3 value
        self.assertEqual(results["LE-0918"].approver, "ap_team")   # $2,500
        self.assertEqual(results["MB-7735"].approver, "ap_lead")   # $12,480

    def test_demo_limit_sends_every_matched_invoice_to_the_ap_team(self):
        results = run()
        self.assertEqual({r.approver for r in results.values() if r.posting == READY}, {"ap_team"})

    def test_price_above_amount(self):
        f = run()["TH-4422"].mismatches[0]
        self.assertEqual(f.amount, Decimal("192.00"))  # 12 x ($412 - $396)

    def test_duplicate_points_to_the_posted_invoice(self):
        r = run()["PG-3290"]
        self.assertEqual(r.duplicate_of["posted_on"], "2026-11-24")


class LiveChanges(unittest.TestCase):
    def test_price_tolerance_5_percent_turns_the_price_mismatch_into_a_pass(self):
        results = run(price_tolerance_pct=Decimal("5"))
        self.assertEqual(results["TH-4422"].posting, READY)
        self.assertEqual(results["TH-4422"].codes, {"PRICE_INSIDE_TOLERANCE"})
        self.assertIn("PRICE_ABOVE", results["TH-4430"].codes)  # 8.1% stays a mismatch

    def test_lower_approval_limit_sends_more_invoices_to_the_ap_lead(self):
        results = run(approval_limit_usd=Decimal("2000"))
        self.assertEqual(results["LE-0918"].posting, READY)  # $2,500, still matched
        self.assertEqual(results["LE-0918"].approver, "ap_lead")

    def test_missing_receipt_is_flagged_after_three_working_days(self):
        results = run(as_of="2026-12-16")  # arrived Fri Dec 11, three working days later
        self.assertEqual(results["LE-0931"].posting, HELD)
        self.assertEqual(results["LE-0931"].codes, {"NO_RECEIPT"})

    def test_adding_the_receipt_row_clears_the_wait(self):
        data = data_io.load_seed()
        data["receipts"].append({"receipt_id": "GR-5027", "po_number": "PO-10412", "line_no": 1,
                                 "qty_received": 60, "date_received": "2026-12-11", "delivery_note": "DN-LE-071"})
        self.assertEqual(run(data=data)["LE-0931"].posting, READY)


def variant(number, **changes):
    """A copy of a seed invoice with a new email and invoice number, plus changes."""
    data = data_io.load_seed()
    inv = copy.deepcopy(next(i for i in data["invoices"] if i["invoice_number"] == number))
    inv.update(message_id=f"msg-test-{number}", invoice_number=f"{number}-T", **changes)
    data["invoices"] = [inv]
    return data


class Slide3(unittest.TestCase):
    """Check names, owners and suggested actions follow the launch plan."""

    def test_check_names_are_the_slide_rows(self):
        self.assertEqual(list(CHECKS.values()), [
            "Duplicate or unknown sender", "Invoice usable", "PO and receipt usable and match", "Vendor and item (invoice vs PO)",
            "Price and currency (invoice vs PO)", "Quantity (invoice vs PO and receipt)"])

    def card(self, results, number):
        r = results[number]
        return card_lines(r.mismatches[0], r, settings_mod.load())[2]

    def test_card_actions_and_owners(self):
        results = run()
        self.assertEqual(self.card(results, "PG-3290"), "Flag the invoice · Owner: Maya, AP team")
        self.assertEqual(self.card(results, "QF-2311"), "Ask owner to fix their record · Owner: Luis, Procurement")
        self.assertEqual(self.card(results, "FP-5534"), "Suggest the likely PO and ask owner to confirm · Owner: Luis, Procurement")
        self.assertEqual(self.card(results, "PG-3315"), "No likely PO found. Ask owner to confirm the vendor and PO · Owner: Luis, Procurement")
        self.assertEqual(self.card(results, "TH-4422"), "Ask owner which currency or price is correct · Owner: Luis, Procurement")
        self.assertEqual(self.card(results, "LE-0931"), "Ask owner whether the goods arrived · Owner: Dana, Warehouse")
        self.assertEqual(self.card(results, "BS-1195"), "Ask owner when the rest arrives · Owner: Luis, Procurement")

    def test_no_card_text_has_a_semicolon_or_em_dash(self):
        s = settings_mod.load()
        for as_of in ("2026-12-11", "2026-12-16"):
            for r in run(as_of=as_of).values():
                for f in r.findings:
                    for line in card_lines(f, r, s):
                        self.assertNotIn(";", line)
                        self.assertNotIn("\u2014", line)

    def test_unreadable_invoice_goes_to_the_vendor_for_a_revised_invoice(self):
        data = variant("PG-3307", invoice_date="")
        r = run(data=data)["PG-3307-T"]
        f = r.mismatches[0]
        self.assertEqual((f.code, f.check_name, f.owner, f.draft_note), ("UNREADABLE", "Invoice usable", "vendor", True))
        self.assertEqual(card_lines(f, r, settings_mod.load())[2],
                         "Fill the field, or send a note requesting revised invoice · Owner: Pebblecrest Gaskets (vendor)")

    def test_wrong_vendor_suggests_the_likely_po(self):
        r = run(data=variant("PG-3307", po_number="PO-10415"))["PG-3307-T"]  # a Tindlewood PO
        self.assertEqual(r.codes, {"VENDOR_DIFFERS"})
        self.assertEqual(r.proposed_po, "PO-10405")

    def test_wrong_item_suggests_the_likely_po(self):
        inv = variant("FP-5520")["invoices"][0]
        inv["lines"][0]["sku"] = "FP-SW18"  # on PO-10410, not on PO-10403
        r = run(data={**data_io.load_seed(), "invoices": [inv]})["FP-5520-T"]
        self.assertEqual(r.codes, {"LINE_NOT_ON_PO"})
        self.assertEqual(r.proposed_po, "PO-10410")

    def test_invoiced_above_the_po_quantity_is_a_quantity_mismatch(self):
        inv = variant("PG-3307")["invoices"][0]
        inv["lines"][0].update(qty=400, amount="3680.00")
        inv["total"] = "3680.00"
        r = run(data={**data_io.load_seed(), "invoices": [inv]})["PG-3307-T"]
        f = next(f for f in r.mismatches if f.code == "OVER_PO_QTY")
        self.assertEqual(f.check_name, "Quantity (invoice vs PO and receipt)")
        self.assertEqual(f.action, "Ask owner whether the extra is accepted")


class Reruns(unittest.TestCase):
    def test_rerun_with_this_runs_entries_on_record_gives_the_same_answer(self):
        data = data_io.load_seed()
        first = run(data=copy.deepcopy(data))
        line_no = {(p["po_number"], ln["sku"]): ln["line_no"] for p in data["pos"] for ln in p["lines"]}
        # step 2 writes an entry for every invoice that is not a duplicate
        for inv in data["invoices"]:
            r = first[inv["invoice_number"]]
            if r.posting == DUPLICATE:
                continue
            data["entries"].append({
                "vendor_id": r.vendor_id, "invoice_number": inv["invoice_number"], "po_number": r.po_number,
                "invoice_date": inv["invoice_date"], "total": inv["total"], "status": "unposted",
                "source_message_id": inv["message_id"],
                "lines": [{"po_line": line_no[(r.po_number, ln["sku"])], "sku": ln["sku"], "qty": ln["qty"]}
                          for ln in inv["lines"] if (r.po_number, ln["sku"]) in line_no],
            })
        second = run(data=data)
        self.assertEqual({k: (v.posting, v.codes) for k, v in first.items()},
                         {k: (v.posting, v.codes) for k, v in second.items()})

    def test_same_invoice_emailed_twice_in_one_run_is_a_duplicate(self):
        data = data_io.load_seed()
        again = copy.deepcopy(next(i for i in data["invoices"] if i["invoice_number"] == "MB-7713"))
        again["message_id"] = "msg-resend-mb7713"
        again["email"]["received_at"] = "2026-12-11T12:00:00-08:00"
        data["invoices"].append(again)
        s = settings_mod.load()
        results = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], AS_OF).match_all(data["invoices"])
        postings = [r.posting for r in results if r.invoice_number == "MB-7713"]
        self.assertEqual(postings, [DUPLICATE, DUPLICATE])  # slide 3: flag both copies


class Settings(unittest.TestCase):
    def test_unreadable_setting_stops_the_run_and_names_it(self):
        bad = {"client_name": "X", "steps": {str(i): "s" for i in range(1, 6)},
               "rules": {"price_tolerance_pct": "two", "quantity_tolerance_pct": "1",
                         "receipt_wait_working_days": "3", "approval_limit_usd": "10000"},
               "contacts": {r: {"name": "n"} for r in settings_mod.CONTACT_ROLES}}
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            settings_mod.parse(bad)
        self.assertIn("Price tolerance", str(ctx.exception))

    def test_written_forms_of_numbers_are_read(self):
        ok = {"client_name": "X", "steps": {str(i): "s" for i in range(1, 6)},
              "rules": {"price_tolerance_pct": "5%", "quantity_tolerance_pct": "1",
                        "receipt_wait_working_days": "3", "approval_limit_usd": "$10,000"},
              "contacts": {r: {"name": "n"} for r in settings_mod.CONTACT_ROLES},
              "owners": {k: "procurement" for k, _, _ in settings_mod.MISMATCH_TYPES}}
        s = settings_mod.parse(ok)
        self.assertEqual(s.rules.price_tolerance_pct, Decimal("5"))
        self.assertEqual(s.rules.approval_limit_usd, Decimal("10000"))

    def test_working_days_skip_weekends(self):
        from datetime import date
        self.assertEqual(working_days_between(date(2026, 12, 11), date(2026, 12, 14)), 1)  # Fri to Mon


if __name__ == "__main__":
    unittest.main()
