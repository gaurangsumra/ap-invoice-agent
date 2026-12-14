"""The Decisions message: what Approve, Reject and no choice do for each kind of item."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, decisions, entries as entries_mod, rails, settings as settings_mod  # noqa: E402
from apagent.match import Matcher  # noqa: E402


def setup(as_of="2026-12-11"):
    s = settings_mod.load()
    d = data_io.load_seed()
    results = Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], as_of).match_all(d["invoices"])
    return s, d, results, decisions.rows_for(results, s)


class Rows(unittest.TestCase):
    def test_one_row_per_item_that_needs_a_person_and_none_for_waits(self):
        s, d, results, rows = setup()
        numbers = [r.invoice_number for r in rows]
        self.assertEqual(len(numbers), 20)  # no waits on Dec 11: the older ones are past 3 working days
        self.assertIn("LE-0931", numbers)
        self.assertIn("BS-1195", numbers)
        self.assertEqual(sum(r.kind == "post" for r in rows), 10)

    def test_row_names_the_approver(self):
        s, d, results, rows = setup()
        label = {r.invoice_number: r.label for r in rows}
        self.assertTrue(label["MB-7735"].endswith("Approver: Maya, AP team"))  # demo limit is raised
        self.assertTrue(label["QF-2291"].endswith("Approver: Maya, AP team"))

    def test_after_three_working_days_the_waits_get_rows(self):
        numbers = [r.invoice_number for r in setup("2026-12-16")[3]]
        self.assertIn("LE-0931", numbers)
        self.assertIn("BS-1195", numbers)

    def test_row_labels_follow_the_copy_rules(self):
        for as_of in ("2026-12-11", "2026-12-16"):
            rails.check_copy([r.label for r in setup(as_of)[3]])


class Choices(unittest.TestCase):
    def run_choices(self, choices, as_of="2026-12-11"):
        """choices by invoice number, turned into the message IDs the Decisions message uses."""
        s, d, results, rows = setup(as_of)
        mid = {r.invoice_number: r.message_id for r in results}
        return decisions.apply(rows, {mid[k]: v for k, v in choices.items()}, results, s)

    def test_approve_on_a_matched_invoice_posts_it(self):
        effects, shown = self.run_choices({"QF-2291": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}})
        self.assertEqual([(e.kind, e.invoice_number, e.by) for e in effects], [("post", "QF-2291", "Maya")])
        self.assertIn("Approve, chosen by Maya", next(x for x in shown if x.startswith("QF-2291")))

    def test_approve_on_a_mismatch_sends_the_note_to_the_owners_channel(self):
        effects, _ = self.run_choices({"TH-4422": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}})
        e = effects[0]
        self.assertEqual((e.kind, e.channel, e.to), ("send_note", "#procurement", "Luis, Procurement"))
        self.assertEqual(e.text, "Sent to Luis in #procurement")
        self.assertNotIn("post", [x.kind for x in effects])

    def test_approve_on_the_flagged_short_receipt_goes_to_procurement(self):
        effects, _ = self.run_choices({"BS-1195": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}}, as_of="2026-12-16")
        self.assertEqual((effects[0].kind, effects[0].channel), ("send_note", "#procurement"))

    def test_approve_on_a_missing_receipt_goes_to_the_warehouse(self):
        effects, _ = self.run_choices({"LE-0931": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}}, as_of="2026-12-16")
        self.assertEqual((effects[0].kind, effects[0].channel), ("send_note", "#warehouse"))

    def test_invoice_with_two_mismatches_gets_a_note_for_each(self):
        effects, _ = self.run_choices({"TH-4430": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}}, as_of="2026-12-16")
        self.assertEqual([e.kind for e in effects], ["send_note", "send_note"])

    def test_approve_on_a_flag_only_item_is_logged_and_sends_nothing(self):
        effects, _ = self.run_choices({"PG-3290": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"},
                                       "QF-2311": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}})
        self.assertEqual({e.kind for e in effects}, {"agreed"})
        self.assertEqual(effects[0].text, "Flag the invoice. Agreed by Maya. Nothing was sent")

    def test_reject_sends_nothing_and_logs_who_took_it(self):
        effects, shown = self.run_choices({"TH-4422": {"choice": "reject", "by": "Maya"},
                                           "QF-2291": {"choice": "reject", "by": "Maya"}})
        self.assertEqual({e.kind for e in effects}, {"handled_by_person"})
        self.assertEqual(next(e.text for e in effects if e.invoice_number == "TH-4422"), "Maya took TH-4422 on. Nothing was sent")
        self.assertTrue(any("Reject, chosen by Maya" in x for x in shown))

    def test_no_choice_does_nothing(self):
        effects, shown = self.run_choices({})
        self.assertEqual(effects, [])
        self.assertTrue(all(x.endswith("no choice, comes back next run") for x in shown))

    def test_a_choice_without_a_name_counts_as_no_choice(self):
        effects, _ = self.run_choices({"QF-2291": {"choice": "approve", "by": ""}})
        self.assertEqual(effects, [])

    def test_approve_from_someone_other_than_the_approver_is_refused_and_shown(self):
        effects, shown = self.run_choices({"QF-2291": {"choice": "approve", "by": "Luis", "user": "U0SOMEONEELSE"}})
        self.assertEqual([(e.kind, e.invoice_number) for e in effects], [("refused", "QF-2291")])
        self.assertIn("Only Maya, AP team can approve QF-2291", effects[0].text)
        self.assertIn("Approve refused, Luis is not the approver", next(x for x in shown if x.startswith("QF-2291")))

    def test_one_refused_approve_does_not_stop_the_others(self):
        effects, _ = self.run_choices({"QF-2291": {"choice": "approve", "by": "Luis", "user": "U0X"},
                                       "LE-0918": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}})
        self.assertEqual(sorted((e.kind, e.invoice_number) for e in effects), [("post", "LE-0918"), ("refused", "QF-2291")])

    def test_a_choice_for_an_item_with_no_row_is_ignored(self):
        effects, _ = self.run_choices({"LE-0931": {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}},
                                      as_of="2026-12-04")   # LE-0931 is still waiting on Dec 4, so it has no row
        self.assertEqual(effects, [])

    def test_approve_all_then_post_only_matched_invoices(self):
        s, d, results, rows = setup()
        choices = {r.message_id: {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"} for r in rows}
        effects, _ = decisions.apply(rows, choices, results, s)
        entries, _ = entries_mod.write_run(d["entries"], results, d["invoices"], d["pos"])
        by = {r.invoice_number: r for r in results}
        for e in effects:
            if e.kind == "post":
                r = by[e.invoice_number]
                entries, _ = entries_mod.post(entries, r, choices[r.message_id], "2026-12-14", settings_mod.load())
        posted = sorted(e["invoice_number"] for e in entries if e["status"] == "posted" and e.get("posted_by") == "Maya")
        self.assertEqual(posted, sorted(r.invoice_number for r in results if r.posting == "ready_to_post"))
        self.assertEqual(len(posted), 10)


class Collisions(unittest.TestCase):
    def test_same_invoice_in_two_emails_gets_two_rows_and_choices_never_collide(self):
        import copy
        s = settings_mod.load()
        d = data_io.load_seed()
        again = copy.deepcopy(next(i for i in d["invoices"] if i["invoice_number"] == "MB-7713"))
        again["message_id"] = "msg-resend"
        again["email"]["received_at"] = "2026-12-11T12:00:00-08:00"
        d["invoices"].append(again)
        results = Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all(d["invoices"])
        rows = [r for r in decisions.rows_for(results, s) if r.invoice_number == "MB-7713"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r.kind for r in rows}, {"action"})  # both copies flagged, neither offered for posting
        effects, _ = decisions.apply(rows, {rows[0].message_id: {"choice": "reject", "by": "Maya"}}, results, s)
        self.assertEqual(len(effects), 1)

    def test_posted_invoice_is_not_offered_again(self):
        s, d, results, rows = setup()
        entries, _ = entries_mod.write_run(d["entries"], results, d["invoices"], d["pos"])
        r = next(x for x in results if x.invoice_number == "QF-2291")
        entries, _ = entries_mod.post(entries, r, {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-14", settings_mod.load())
        again = Matcher(s, d["vendors"], d["pos"], d["receipts"], entries, "2026-12-14").match_all(d["invoices"])
        self.assertNotIn("QF-2291", [x.invoice_number for x in decisions.rows_for(again, s, entries)])


if __name__ == "__main__":
    unittest.main()
