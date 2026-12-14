"""A revised invoice the agent asked for (option B, agreed Dec 11).

The story in the demo data:
  Dec 11  LE-0944 arrives with no invoice date. Held, owned by the vendor. The AP person clicks Approve, and the
          agent emails Lumenford for a revised invoice. The entry records the request.
  Dec 14  Lumenford sends LE-0944 again, date filled. Same number, so it would be a duplicate. But the agent asked
          for it, so it is flagged as a revised copy, checked in full right away, and replaces the earlier copy.
          Nothing posts until the approver clicks Approve.
"""
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, decisions, entries as entries_mod, rails, settings as settings_mod, vendor_notes  # noqa: E402
from apagent.match import DUPLICATE, HELD, READY, REPLACED, Matcher  # noqa: E402

INBOX = "ap.agent.demo@example.com"
MAYA = {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}
OLD, NEW = "msg-2026-12-11-le0944", "msg-2026-12-14-le0944"


def match(data, entries, as_of):
    s = settings_mod.load()
    return Matcher(s, data["vendors"], data["pos"], data["receipts"], entries, as_of).match_all(data["invoices"])


def by_message(results):
    return {r.message_id: r for r in results}


def day_one():
    """Dec 11: run, enter, Approve the vendor note, email it, record the request. Returns the entries after."""
    s = settings_mod.load()
    d = data_io.load_seed(as_of="2026-12-11")
    results = match(d, d["entries"], "2026-12-11")
    entries, _ = entries_mod.write_run(d["entries"], results, d["invoices"], d["pos"])
    rows = decisions.rows_for(results, s, entries)
    effects, _ = decisions.apply(rows, {OLD: MAYA}, results, s, inbox=INBOX)
    google = mock.MagicMock()
    google.inbox_address.return_value = INBOX
    sent = vendor_notes.deliver(effects, google)
    entries, marked = entries_mod.record_vendor_notes(entries, sent, "2026-12-11")
    return entries, sent, marked


def later_run(entries, as_of="2026-12-16", data=None):
    d = data or data_io.load_seed(as_of=as_of)
    results = match(d, entries, as_of)
    out, counts = entries_mod.write_run(entries, results, d["invoices"], d["pos"])
    return d, results, out, counts


def le0944(entries):
    return [e for e in entries if e["invoice_number"] == "LE-0944"]


class Arrival(unittest.TestCase):
    def test_the_revised_copy_is_not_in_the_inbox_until_dec_14(self):
        ids = lambda as_of: [i["message_id"] for i in data_io.load_seed(as_of=as_of)["invoices"]]  # noqa: E731
        self.assertNotIn(NEW, ids("2026-12-11"))
        self.assertNotIn(NEW, ids("2026-12-13"))
        self.assertIn(NEW, ids("2026-12-14"))
        self.assertEqual(len(ids("2026-12-16")), 21)
        self.assertEqual(len(data_io.load_seed()["invoices"]), 20)  # no date given: the Dec 11 inbox

    def test_day_one_the_missing_date_goes_to_the_vendor(self):
        d = data_io.load_seed(as_of="2026-12-11")
        r = by_message(match(d, d["entries"], "2026-12-11"))[OLD]
        f = r.mismatches[0]
        self.assertEqual((r.posting, f.code, f.owner, f.draft_note), (HELD, "UNREADABLE", "vendor", True))
        self.assertIn("invoice date", f.what.lower())


class Wording(unittest.TestCase):
    def test_a_missing_field_is_named_in_plain_words_on_the_card(self):
        d = data_io.load_seed()
        for field, words in (("invoice_number", "invoice number"), ("invoice_date", "invoice date"),
                             ("total", "total"), ("currency", "currency")):
            inv = copy.deepcopy(next(i for i in d["invoices"] if i["invoice_number"] == "QF-2291"))
            inv[field] = ""
            inv["message_id"] = f"msg-blank-{field}"
            with self.subTest(field=field):
                r = match({**d, "invoices": [inv]}, d["entries"], "2026-12-11")[0]
                self.assertEqual(r.codes, {"UNREADABLE"})
                self.assertIn(words, r.mismatches[0].what.lower())
                self.assertNotIn("_", r.mismatches[0].what)


class TheRequest(unittest.TestCase):
    def test_approve_emails_lumenford_and_the_entry_records_the_request(self):
        entries, sent, marked = day_one()
        self.assertEqual([(e.invoice_number, e.to) for e in sent], [("LE-0944", "ap.agent.demo+lumenford@example.com")])
        self.assertEqual(marked, 1)
        self.assertEqual([e["revision_requested_on"] for e in le0944(entries)], ["2026-12-11"])

    def test_a_note_that_was_not_emailed_records_nothing(self):
        s = settings_mod.load()
        d = data_io.load_seed(as_of="2026-12-11")
        results = match(d, d["entries"], "2026-12-11")
        entries, _ = entries_mod.write_run(d["entries"], results, d["invoices"], d["pos"])
        effects, _ = decisions.apply(decisions.rows_for(results, s, entries), {OLD: MAYA}, results, s, inbox=None)
        entries, marked = entries_mod.record_vendor_notes(entries, effects, "2026-12-11")
        self.assertEqual(marked, 0)
        self.assertIsNone(le0944(entries)[0]["revision_requested_on"])

    def test_the_request_survives_a_rerun_before_the_revised_copy_arrives(self):
        entries, _, _ = day_one()
        _, results, out, _ = later_run(entries, as_of="2026-12-11")
        self.assertEqual(le0944(out)[0]["revision_requested_on"], "2026-12-11")
        self.assertEqual(by_message(results)[OLD].posting, HELD)


class TheRevisedCopy(unittest.TestCase):
    def setUp(self):
        self.entries, _, _ = day_one()
        self.d, self.results, self.out, self.counts = later_run(self.entries)
        self.by = by_message(self.results)

    def test_flagged_as_a_revised_copy_and_checked_in_full_right_away(self):
        r = self.by[NEW]
        self.assertEqual((r.posting, r.codes), (READY, {"REVISED_COPY"}))
        self.assertEqual(r.notes[0].what, "Revised copy of LE-0944, requested Dec 11")
        self.assertEqual(r.notes[0].check_name, "Duplicate or unknown sender")

    def test_the_earlier_copy_is_logged_but_gets_no_row_and_no_entry(self):
        old = self.by[OLD]
        self.assertEqual(old.posting, REPLACED)
        rows = decisions.rows_for(self.results, settings_mod.load(), self.out)
        self.assertEqual([r.message_id for r in rows if r.invoice_number == "LE-0944"], [NEW])
        rails.check_complete(self.d["invoices"], self.results)  # 20 received, 20 logged

    def test_the_row_says_revised_copy_and_waits_for_the_approver(self):
        row = next(r for r in decisions.rows_for(self.results, settings_mod.load(), self.out) if r.message_id == NEW)
        self.assertEqual(row.kind, "post")
        self.assertIn("LE-0944 · Lumenford Electrical · $960.00 · revised copy, matched, post it", row.label)

    def test_the_entry_now_points_at_the_revised_copy(self):
        [e] = le0944(self.out)
        self.assertEqual((e["source_message_id"], e["replaces_message_id"], e["revision_requested_on"]),
                         (NEW, OLD, "2026-12-11"))
        self.assertEqual((e["invoice_date"], e["match_result"], e["status"]), ("2026-12-10", "Ready for approval", "unposted"))

    def test_a_rerun_gives_the_same_answer_and_changes_nothing(self):
        _, again, out2, counts = later_run(self.out)
        self.assertEqual([(r.message_id, r.posting, r.codes) for r in again],
                         [(r.message_id, r.posting, r.codes) for r in self.results])
        self.assertEqual(out2, self.out)
        self.assertEqual(counts["added"], 0)

    def test_approve_posts_it_and_it_is_not_offered_again(self):
        s = settings_mod.load()
        out, posted = entries_mod.post(self.out, self.by[NEW], MAYA, "2026-12-16", s)
        self.assertTrue(posted)
        _, again, out2, _ = later_run(out)
        self.assertNotIn("LE-0944", [r.invoice_number for r in decisions.rows_for(again, s, out2)])
        self.assertEqual(le0944(out2)[0]["status"], "posted")

    def test_quantities_are_not_counted_twice(self):
        self.assertNotIn("OVER_PO_QTY", self.by[NEW].codes)

    def test_texts_follow_the_copy_rules(self):
        rows = decisions.rows_for(self.results, settings_mod.load(), self.out)
        texts = [f.what for f in self.by[NEW].findings + self.by[OLD].findings]
        texts += [f.why for f in self.by[NEW].findings + self.by[OLD].findings] + [r.label for r in rows]
        rails.check_copy(texts)


class WhenItIsJustADuplicate(unittest.TestCase):
    def test_without_a_request_both_copies_are_flagged(self):
        d = data_io.load_seed(as_of="2026-12-16")
        by = by_message(match(d, d["entries"], "2026-12-16"))
        self.assertEqual((by[OLD].posting, by[NEW].posting), (DUPLICATE, DUPLICATE))

    def test_a_copy_that_arrived_before_the_request_is_a_duplicate(self):
        entries, _, _ = day_one()
        for e in le0944(entries):
            e["revision_requested_on"] = "2026-12-15"  # asked after the copy came in
        by = by_message(later_run(entries)[1])
        self.assertEqual(by[NEW].posting, DUPLICATE)

    def test_a_third_copy_after_the_revision_flags_both_copies(self):
        entries, _, _ = day_one()
        _, _, out, _ = later_run(entries)
        d = data_io.load_seed(as_of="2026-12-16")
        third = copy.deepcopy(next(i for i in d["invoices"] if i["message_id"] == NEW))
        third["message_id"] = "msg-2026-12-16-le0944"
        third["email"]["received_at"] = "2026-12-16T08:00:00-08:00"
        d["invoices"].append(third)
        by = by_message(match(d, out, "2026-12-16"))
        self.assertEqual((by[OLD].posting, by[NEW].posting, by["msg-2026-12-16-le0944"].posting),
                         (REPLACED, DUPLICATE, DUPLICATE))  # slide 3: flag both copies
        self.assertIn("REVISED_COPY", by[NEW].codes)

    def test_a_request_on_a_posted_entry_changes_nothing(self):
        entries, _, _ = day_one()
        for e in le0944(entries):
            e["status"] = "posted"
        by = by_message(later_run(entries)[1])
        self.assertEqual(by[NEW].posting, DUPLICATE)


class OtherShapes(unittest.TestCase):
    def test_works_when_the_earlier_email_is_no_longer_in_the_inbox(self):
        entries, _, _ = day_one()
        d = data_io.load_seed(as_of="2026-12-16")
        d["invoices"] = [i for i in d["invoices"] if i["message_id"] != OLD]
        _, results, out, counts = later_run(entries, data=d)
        self.assertEqual(by_message(results)[NEW].posting, READY)
        self.assertEqual(le0944(out)[0]["source_message_id"], NEW)

    def test_a_revised_copy_with_its_own_mismatch_is_held_like_any_invoice(self):
        entries, _, _ = day_one()
        d = data_io.load_seed(as_of="2026-12-16")
        new = next(i for i in d["invoices"] if i["message_id"] == NEW)
        new["lines"][0]["unit_price"] = "7.40"
        new["lines"][0]["amount"] = new["total"] = "1110.00"
        r = by_message(later_run(entries, data=d)[1])[NEW]
        self.assertEqual((r.posting, r.codes), (HELD, {"REVISED_COPY", "PRICE_ABOVE"}))


if __name__ == "__main__":
    unittest.main()
