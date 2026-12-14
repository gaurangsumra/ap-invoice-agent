"""Edges of the match: exact tolerance boundaries, day counts, odd inputs, and random invoices.

Run from prototype/:  python3 -m unittest discover -s tests -v
"""
import copy
import dataclasses
import random
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, settings as settings_mod  # noqa: E402
from apagent.cards import card_lines  # noqa: E402
from apagent.match import CHECKS, DUPLICATE, HELD, READY, WAITING, Matcher, working_days_between  # noqa: E402


def settings(**rules):
    s = settings_mod.load()
    return dataclasses.replace(s, rules=dataclasses.replace(s.rules, **rules)) if rules else s


def one(inv, data=None, as_of="2026-12-11", **rules):
    data = data or data_io.load_seed()
    m = Matcher(settings(**rules), data["vendors"], data["pos"], data["receipts"], data["entries"], as_of)
    return m.match_all([inv])[0]


def seed_invoice(number):
    return copy.deepcopy(next(i for i in data_io.load_seed()["invoices"] if i["invoice_number"] == number))


def arrived_dec_11(inv, at="2026-12-11T09:00:00-08:00"):
    """The wait tests need an invoice that arrived Fri Dec 11. The seed's waits now arrive before last week."""
    inv["email"]["received_at"] = at
    return inv


def reprice(inv, unit_price):
    """Change the unit price on a one-line invoice and keep its total consistent."""
    ln = inv["lines"][0]
    ln["unit_price"] = str(unit_price)
    ln["amount"] = str((Decimal(str(ln["qty"])) * Decimal(str(unit_price))).quantize(Decimal("0.01")))
    inv["total"] = ln["amount"]
    inv["message_id"] = f"msg-edge-{unit_price}"
    inv["invoice_number"] = f"{inv['invoice_number']}-E"
    return inv


class PriceBoundaries(unittest.TestCase):
    # TH-4422: 12 gear pumps, PO price $396.00. Line value at PO price = $4,752.00, 2% = $95.04
    def test_exactly_at_tolerance_passes(self):
        r = one(reprice(seed_invoice("TH-4422"), "403.92"))  # 12 x 7.92 = 95.04 over
        self.assertEqual(r.posting, READY)
        self.assertEqual(r.codes, {"PRICE_INSIDE_TOLERANCE"})

    def test_one_cent_per_unit_over_tolerance_is_a_mismatch(self):
        r = one(reprice(seed_invoice("TH-4422"), "403.93"))  # 95.16 over
        self.assertEqual(r.codes, {"PRICE_ABOVE"})

    def test_same_price_is_clean(self):
        r = one(reprice(seed_invoice("TH-4422"), "396.00"))
        self.assertEqual((r.posting, r.codes), (READY, set()))

    def test_far_below_po_is_flagged_to_procurement(self):
        r = one(reprice(seed_invoice("TH-4422"), "1.00"))
        self.assertEqual((r.posting, r.codes), (HELD, {"PRICE_BELOW"}))
        f = r.mismatches[0]
        self.assertEqual((f.check, f.owner, f.action), (4, "procurement", "Ask owner which currency or price is correct"))

    def test_slightly_below_po_passes_with_a_note(self):
        r = one(reprice(seed_invoice("TH-4422"), "390.00"))  # 1.5% under
        self.assertEqual((r.posting, r.codes), (READY, {"PRICE_BELOW_INSIDE_TOLERANCE"}))

    def test_exactly_two_percent_below_passes_and_one_cent_more_is_flagged(self):
        self.assertEqual(one(reprice(seed_invoice("TH-4422"), "388.08")).posting, READY)  # 396.00 less 2%
        self.assertEqual(one(reprice(seed_invoice("TH-4422"), "388.07")).codes, {"PRICE_BELOW"})

    def test_zero_tolerance_flags_any_increase(self):
        r = one(reprice(seed_invoice("TH-4422"), "396.01"), price_tolerance_pct=Decimal("0"))
        self.assertEqual(r.codes, {"PRICE_ABOVE"})


class QuantityBoundaries(unittest.TestCase):
    def test_short_by_one_percent_of_the_po_passes(self):
        # BS-1195: PO 100 bars, 90 received, invoice bills 100. Tolerance 1 bar at 1%.
        data = data_io.load_seed()
        for rc in data["receipts"]:
            if rc["po_number"] == "PO-10413":
                rc["qty_received"] = 99
        self.assertEqual(one(seed_invoice("BS-1195"), data=data).posting, READY)

    def test_short_by_more_than_one_percent_waits(self):
        data = data_io.load_seed()
        for rc in data["receipts"]:
            if rc["po_number"] == "PO-10413":
                rc["qty_received"] = 98
        self.assertEqual(one(arrived_dec_11(seed_invoice("BS-1195")), data=data).codes, {"SHORT_RECEIPT_WAITING"})

    def test_ten_percent_quantity_tolerance_accepts_the_short_receipt(self):
        r = one(seed_invoice("BS-1195"), quantity_tolerance_pct=Decimal("10"))
        self.assertEqual(r.posting, READY)


class PartialInvoice(unittest.TestCase):
    def test_an_invoice_for_less_than_was_received_passes_and_the_rest_stays_open(self):
        inv = seed_invoice("QF-2304")
        ln = inv["lines"][0]
        ln["qty"], ln["amount"] = 3000, "1080.00"
        inv["total"] = "1080.00"
        r = one(inv)
        self.assertEqual((r.posting, r.codes), (READY, {"PARTIAL_INVOICE"}))
        self.assertEqual(r.notes[0].what,
                         "Invoice covers 3,000 of the 5,000 units received, the rest stays open on the PO")


class WaitDays(unittest.TestCase):
    def test_day_counts_for_an_invoice_that_arrived_on_friday(self):
        inv = arrived_dec_11(seed_invoice("LE-0931"))  # arrived Fri Dec 11
        expected = {"2026-12-11": "day 1 of 3", "2026-12-12": "day 1 of 3", "2026-12-13": "day 1 of 3",
                    "2026-12-14": "day 2 of 3", "2026-12-15": "day 3 of 3"}
        for as_of, text in expected.items():
            with self.subTest(as_of=as_of):
                r = one(copy.deepcopy(inv), as_of=as_of)
                self.assertEqual(r.posting, WAITING)
                self.assertIn(text, r.mismatches[0].what)
        r = one(copy.deepcopy(inv), as_of="2026-12-16")
        self.assertEqual((r.posting, r.codes), (HELD, {"NO_RECEIPT"}))

    def test_monday_demo_shows_day_2(self):
        self.assertIn("day 2 of 3", one(arrived_dec_11(seed_invoice("BS-1195")), as_of="2026-12-14").mismatches[0].what)

    def test_a_one_day_wait_flags_the_next_working_day(self):
        r = one(arrived_dec_11(seed_invoice("LE-0931")), as_of="2026-12-14", receipt_wait_working_days=1)
        self.assertEqual(r.codes, {"NO_RECEIPT"})

    def test_card_says_the_wait_from_settings(self):
        r = one(arrived_dec_11(seed_invoice("LE-0931")), receipt_wait_working_days=5)
        self.assertEqual(r.mismatches[0].action, "Wait 5 working days")

    def test_receipt_dated_after_the_run_date_is_not_counted(self):
        data = data_io.load_seed()
        data["receipts"].append({"receipt_id": "GR-9", "po_number": "PO-10412", "line_no": 1, "qty_received": 60,
                                 "date_received": "2026-12-20", "delivery_note": "DN"})
        self.assertEqual(one(arrived_dec_11(seed_invoice("LE-0931")), data=data).posting, WAITING)

    def test_working_days(self):
        cases = [((2026, 12, 11), (2026, 12, 11), 0), ((2026, 12, 11), (2026, 12, 12), 0),
                 ((2026, 12, 11), (2026, 12, 14), 1), ((2026, 12, 11), (2026, 12, 18), 5),
                 ((2026, 12, 12), (2026, 12, 13), 0), ((2026, 12, 14), (2026, 12, 11), 0)]
        for a, b, n in cases:
            with self.subTest(start=a, end=b):
                self.assertEqual(working_days_between(date(*a), date(*b)), n)


class OddInputs(unittest.TestCase):
    def test_unknown_vendor_goes_to_the_ap_team(self):
        inv = seed_invoice("QF-2291")
        inv["email"]["from"] = "Someone <billing@unknown-vendor.example>"
        inv["vendor_name"] = "Unknown Vendor Co"
        r = one(inv)
        self.assertEqual((r.codes, r.mismatches[0].owner), ({"VENDOR_UNKNOWN"}, "ap_team"))
        self.assertEqual((r.mismatches[0].check_name, r.mismatches[0].action), ("Duplicate or unknown sender", "Flag the invoice"))

    def test_a_known_name_from_an_address_not_on_record_is_held(self):
        inv = seed_invoice("QF-2291")
        inv["email"]["from"] = "Accounts <ap@other-mailbox.example>"
        r = one(inv)
        self.assertEqual((r.posting, r.codes, r.vendor_id), (HELD, {"SENDER_NOT_ON_RECORD"}, "V101"))

    def test_lines_that_dont_add_up(self):
        inv = seed_invoice("QF-2291")
        inv["total"] = "1070.00"
        r = one(inv)
        self.assertEqual(r.codes, {"LINES_DONT_ADD_UP"})
        f = r.mismatches[0]
        self.assertEqual((f.check_name, f.owner, f.draft_note), ("Invoice usable", "vendor", True))
        self.assertEqual(f.action, "Fill the field, or send a note requesting revised invoice")

    def test_a_one_cent_rounding_difference_is_allowed(self):
        inv = seed_invoice("QF-2291")
        inv["total"] = "1060.01"
        self.assertEqual(one(inv).posting, READY)

    def test_other_currency(self):
        inv = seed_invoice("QF-2291")
        inv["currency"] = "MXN"
        r = one(inv)
        self.assertEqual(r.codes, {"CURRENCY_DIFFERS"})
        self.assertEqual(r.mismatches[0].action, "Ask owner which currency or price is correct")

    def test_lowercase_currency_is_read(self):
        inv = seed_invoice("QF-2291")
        inv["currency"] = "usd"
        self.assertEqual(one(inv).posting, READY)

    def test_unit_differs(self):
        inv = seed_invoice("PG-3307")
        inv["lines"][0]["unit"] = "BOX"
        self.assertEqual(one(inv).codes, {"UNIT_DIFFERS"})

    def test_po_number_not_in_the_po_list_suggests_the_likely_po(self):
        inv = seed_invoice("FP-5534")
        inv["po_number"] = "PO-99999"
        r = one(inv)
        self.assertEqual((r.codes, r.proposed_po), ({"MISSING_PO"}, "PO-10410"))
        self.assertIn("PO PO-99999 is not in the PO list", r.mismatches[0].what)

    def test_two_open_pos_fit_so_the_agent_does_not_pick(self):
        data = data_io.load_seed()
        twin = copy.deepcopy(next(p for p in data["pos"] if p["po_number"] == "PO-10410"))
        twin["po_number"] = "PO-10499"
        data["pos"].append(twin)
        r = one(seed_invoice("FP-5534"), data=data)
        self.assertEqual(r.proposed_po, None)
        self.assertEqual(r.mismatches[0].action, "No likely PO found. Ask owner to confirm the PO")

    def test_incomplete_po_line(self):
        data = data_io.load_seed()
        po = next(p for p in data["pos"] if p["po_number"] == "PO-10405")
        po["lines"][0]["unit_price"] = ""
        r = one(seed_invoice("PG-3307"), data=data)
        self.assertEqual(r.codes, {"PO_LINE_INCOMPLETE"})
        self.assertEqual(r.mismatches[0].action, "Ask owner to fix their record")

    def test_receipt_row_with_a_blank_field_goes_to_the_warehouse(self):
        for field, words in (("qty_received", "has no quantity"), ("date_received", "has no date")):
            with self.subTest(field=field):
                data = data_io.load_seed()
                row = {"receipt_id": "GR-X", "po_number": "PO-10412", "line_no": 1, "qty_received": 60,
                       "date_received": "2026-12-11", "delivery_note": ""}
                row[field] = None
                data["receipts"].append(row)
                r = one(seed_invoice("LE-0931"), data=data)
                f = r.mismatches[0]
                self.assertEqual((r.codes, f.check_name, f.owner), ({"RECEIPT_INCOMPLETE"}, "PO and receipt usable and match", "warehouse"))
                self.assertIn(words, f.what)
                self.assertEqual(f.action, "Ask owner to fix their record")

    def test_vendor_with_no_email_on_record_does_not_crash_and_is_held(self):
        data = data_io.load_seed()
        data["vendors"][0]["email"] = None
        r = one(seed_invoice("QF-2291"), data=data)
        self.assertEqual((r.posting, r.codes), (HELD, {"SENDER_NOT_ON_RECORD"}))
        self.assertEqual(r.mismatches[0].why, "Came from billing@quillfeather-fasteners.example. On record: no address.")

    def test_currency_is_compared_with_the_po(self):
        data = data_io.load_seed()
        next(p for p in data["pos"] if p["po_number"] == "PO-10401")["currency"] = "MXN"
        r = one(seed_invoice("QF-2291"), data=data)
        self.assertEqual(r.codes, {"CURRENCY_DIFFERS"})
        self.assertIn("PO-10401 is in MXN", r.mismatches[0].what)

    def test_closed_po_is_reported_before_a_currency_problem(self):
        inv = seed_invoice("QF-2311")  # closed PO
        inv["currency"] = "EUR"
        self.assertEqual(one(inv).codes, {"PO_CLOSED"})

    def test_held_invoice_does_not_count_as_billed_so_a_reissue_matches(self):
        """MB-7713 is held on price, the vendor sends a corrected MB-7713R for the same 300 units."""
        data = data_io.load_seed()
        held = {"vendor_id": "V102", "invoice_number": "MB-7713", "po_number": "PO-10402", "status": "unposted",
                "match_result": "Held, mismatch", "source_message_id": "msg-old",
                "lines": [{"po_line": 1, "sku": "x", "qty": 300}]}
        data["entries"].append(held)
        inv = seed_invoice("MB-7713")
        inv.update(invoice_number="MB-7713R", message_id="msg-reissue")
        self.assertEqual(one(inv, data=data).posting, READY)
        held["match_result"] = "Ready for approval"  # had it matched, the same quantity again is too much
        self.assertNotEqual(one(copy.deepcopy(inv), data=data).posting, READY)

    def test_posted_entry_without_a_date_still_reads_as_posted(self):
        data = data_io.load_seed()
        data["entries"][0]["posted_on"] = None
        self.assertIn("already posted", one(seed_invoice("PG-3290"), data=data).mismatches[0].what)

    def test_received_more_than_ordered(self):
        data = data_io.load_seed()
        data["receipts"].append({"receipt_id": "GR-X", "po_number": "PO-10405", "line_no": 1, "qty_received": 100,
                                 "date_received": "2026-12-09", "delivery_note": ""})
        self.assertIn("OVER_RECEIPT", one(seed_invoice("PG-3307"), data=data).codes)

    def test_invoice_number_case_and_spaces_still_catch_a_duplicate(self):
        inv = seed_invoice("PG-3290")
        inv["invoice_number"] = "pg 3290"
        self.assertEqual(one(inv).posting, DUPLICATE)

    def test_missing_invoice_number_is_unreadable(self):
        inv = seed_invoice("QF-2291")
        inv["invoice_number"] = ""
        r = one(inv)
        self.assertEqual((r.invoice_number, r.codes), ("(unread)", {"UNREADABLE"}))

    def test_no_lines_is_unreadable(self):
        inv = seed_invoice("QF-2291")
        inv["lines"] = []
        self.assertEqual(one(inv).codes, {"UNREADABLE"})


class Invariants(unittest.TestCase):
    """Rules that hold for any invoice, checked on the seed set and on 400 random variants."""

    def check(self, results, s):
        for r in results:
            with self.subTest(invoice=r.invoice_number, codes=sorted(r.codes)):
                self.assertIn(r.posting, {READY, WAITING, HELD, DUPLICATE})
                self.assertEqual(r.posting == READY, not r.mismatches)
                self.assertIn(r.approver, {"ap_team", "ap_lead"})
                limit = s.rules.approval_limit_usd
                self.assertEqual(r.approver == "ap_lead", limit is not None and r.total > limit)
                for f in r.findings:
                    self.assertIn(f.check, CHECKS)
                    if f.amount is not None:
                        self.assertGreaterEqual(f.amount, 0)
                    if f.mismatch:
                        self.assertTrue(f.owner, "every mismatch names an owner")
                        lines = card_lines(f, r, s)
                        self.assertLessEqual(len(lines), 3)
                        self.assertLess(len(f.action.split()), 15, f.action)
                        for line in lines:
                            self.assertNotIn(";", line)
                            self.assertNotIn("—", line)
                            self.assertNotRegex(line.lower(), r"\bexception")

    def test_seed_set(self):
        s = settings_mod.load()
        for as_of in ("2026-12-11", "2026-12-14", "2026-12-16"):
            data = data_io.load_seed()
            self.check(Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], as_of)
                       .match_all(data["invoices"]), s)

    def test_random_variants_never_crash_and_keep_the_rules(self):
        rng = random.Random(20261214)
        s = settings_mod.load()
        base = data_io.load_seed()
        for n in range(400):
            inv = copy.deepcopy(rng.choice(base["invoices"]))
            inv["message_id"] = f"msg-fuzz-{n}"
            move = rng.choice(["price", "qty", "po", "currency", "blank", "total", "sku", "none"])
            ln = rng.choice(inv["lines"])
            if move == "price":
                ln["unit_price"] = str((Decimal(ln["unit_price"]) * Decimal(rng.choice(["0.5", "0.99", "1.01", "1.02", "1.5"]))).quantize(Decimal("0.01")))
            elif move == "qty":
                ln["qty"] = rng.choice([0, 1, ln["qty"] * 2, max(ln["qty"] - 1, 0)])
            elif move == "po":
                inv["po_number"] = rng.choice([None, "", "PO-00000", rng.choice(base["pos"])["po_number"]])
            elif move == "currency":
                inv["currency"] = rng.choice(["EUR", "MXN", "usd", ""])
            elif move == "blank":
                inv[rng.choice(["invoice_number", "invoice_date", "total"])] = ""
            elif move == "total":
                inv["total"] = str(Decimal(str(inv["total"])) + Decimal(rng.choice(["0.01", "1", "-5"])))
            elif move == "sku":
                ln["sku"] = rng.choice(["ZZ-NONE", ln["sku"].lower(), rng.choice(base["pos"])["lines"][0]["sku"]])
            if move in ("price", "qty"):
                for line in inv["lines"]:
                    line["amount"] = str((Decimal(str(line["qty"])) * Decimal(line["unit_price"])).quantize(Decimal("0.01")))
                inv["total"] = str(sum(Decimal(line["amount"]) for line in inv["lines"]))
            data = copy.deepcopy(base)
            as_of = rng.choice(["2026-12-11", "2026-12-14", "2026-12-16"])
            results = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], as_of).match_all([inv])
            self.assertEqual(len(results), 1)
            self.check(results, s)

    def test_order_of_arrival_does_not_change_any_result_except_which_copy_is_the_duplicate(self):
        s = settings_mod.load()
        data = data_io.load_seed()
        first = {r.invoice_number: (r.posting, r.codes) for r in
                 Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], "2026-12-11").match_all(data["invoices"])}
        shuffled = list(data["invoices"])
        random.Random(7).shuffle(shuffled)
        second = {r.invoice_number: (r.posting, r.codes) for r in
                  Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], "2026-12-11").match_all(shuffled)}
        self.assertEqual(first, second)  # the match sorts by arrival time, so input order never matters

    def test_matching_does_not_change_its_inputs(self):
        data = data_io.load_seed()
        before = copy.deepcopy(data)
        s = settings_mod.load()
        Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], "2026-12-11").match_all(data["invoices"])
        self.assertEqual(data, before)


class SettingsEdges(unittest.TestCase):
    def base(self):
        return {"client_name": "X", "steps": {str(i): "s" for i in range(1, 6)},
                "rules": {"price_tolerance_pct": "2", "quantity_tolerance_pct": "1",
                          "receipt_wait_working_days": "3", "approval_limit_usd": "10000"},
                "contacts": {r: {"name": "n"} for r in settings_mod.CONTACT_ROLES},
                "owners": {k: "procurement" for k, _, _ in settings_mod.MISMATCH_TYPES}}

    def test_each_bad_value_stops_the_run_and_names_the_setting(self):
        cases = [("price_tolerance_pct", "", "missing"), ("price_tolerance_pct", "-1", "negative"),
                 ("receipt_wait_working_days", "2.5", "whole number"), ("approval_limit_usd", "ten thousand", "not a number"),
                 ("quantity_tolerance_pct", "1..0", "not a number")]
        for field, value, words in cases:
            with self.subTest(field=field, value=value):
                d = self.base()
                d["rules"][field] = value
                with self.assertRaises(settings_mod.SettingsError) as ctx:
                    settings_mod.parse(d)
                self.assertIn(settings_mod.RULE_FIELDS[field].split(" (")[0], str(ctx.exception))
                self.assertIn(words, str(ctx.exception))

    def test_missing_step_contact_or_client_stops_the_run(self):
        for change in ("step", "contact", "client"):
            with self.subTest(change=change):
                d = self.base()
                if change == "step":
                    d["steps"]["4"] = " "
                elif change == "contact":
                    del d["contacts"]["warehouse"]
                else:
                    d["client_name"] = ""
                with self.assertRaises(settings_mod.SettingsError):
                    settings_mod.parse(d)

    def test_spaces_and_written_forms_are_read(self):
        d = self.base()
        d["rules"].update(price_tolerance_pct=" 2.5 % ", approval_limit_usd="USD 12,000")
        s = settings_mod.parse(d)
        self.assertEqual((s.rules.price_tolerance_pct, s.rules.approval_limit_usd), (Decimal("2.5"), Decimal("12000")))

    def test_named_approver_is_gone(self):
        self.assertNotIn("approver", settings_mod.CONTACT_ROLES)
        self.assertNotIn("approver", settings_mod.load().contacts)


if __name__ == "__main__":
    unittest.main()
