"""Notes to vendors: built as emails, sent only to the test inbox with a vendor tag, never anywhere else.

No network and no account: a recording stand-in replaces Gmail.
"""
import copy
import email
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, decisions, rails, settings as settings_mod, vendor_notes  # noqa: E402
from apagent.match import Matcher  # noqa: E402

INBOX = "ap.agent.demo@example.com"
MAYA = {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}


def with_broken_invoices():
    """The seed plus two invoices the vendor must fix: one with a blank date, one whose lines don't add up."""
    s = settings_mod.load()
    d = data_io.load_seed()
    base = next(i for i in d["invoices"] if i["invoice_number"] == "QF-2291")
    blank = copy.deepcopy(base)
    blank.update(invoice_number="QF-9001", invoice_date="", message_id="msg-blank-date")
    sums = copy.deepcopy(base)
    sums.update(invoice_number="QF-9002", total="9999.00", message_id="msg-bad-sum")
    d["invoices"] += [blank, sums]
    results = Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all(d["invoices"])
    return s, results


class Addresses(unittest.TestCase):
    def test_vendor_tag_is_the_first_word_of_the_name(self):
        self.assertEqual(vendor_notes.address_for(INBOX, "Tindlewood Hydraulics"), "ap.agent.demo+tindlewood@example.com")
        self.assertEqual(vendor_notes.address_for("Agent+old@Gmail.com", "Quillfeather Fasteners"),
                         "agent+quillfeather@gmail.com")

    def test_every_demo_vendor_gets_its_own_tag(self):
        names = [v["name"] for v in data_io.load_seed()["vendors"]]
        tags = [vendor_notes.tag_for(n) for n in names]
        self.assertEqual(len(set(tags)), len(tags))

    def test_only_a_tagged_test_inbox_address_is_allowed(self):
        vendor_notes.check_send_to("ap.agent.demo+tindlewood@example.com", INBOX)
        for bad in ["invoices@tindlewood-hydraulics.example", "ap.agent.demo@example.com", "someone+tindlewood@gmail.com",
                    "ap.agent.demo+tindlewood@example.com.evil.example", "ap.agent.demo+tindle wood@gmail.com",
                    "ap.agent.demo+@example.com", "", None, "x <ap.agent.demo+t@example.com>, other@gmail.com"]:
            with self.subTest(to=bad), self.assertRaises(rails.RailError):
                vendor_notes.check_send_to(bad, INBOX)

    def test_unknown_inbox_sends_nothing(self):
        for inbox in ("", None, "not-an-address", "a@b@c"):
            with self.subTest(inbox=inbox), self.assertRaises(rails.RailError):
                vendor_notes.address_for(inbox, "Tindlewood Hydraulics")


class TheNote(unittest.TestCase):
    def setUp(self):
        self.s, results = with_broken_invoices()
        self.by = {r.invoice_number: r for r in results}

    def note(self, number):
        r = self.by[number]
        f = r.mismatches[0]
        return f, vendor_notes.build(f, r, self.s, INBOX, "Maya")

    def test_blank_field_and_bad_sum_are_owned_by_the_vendor(self):
        self.assertEqual(self.by["QF-9001"].codes, {"UNREADABLE"})
        self.assertEqual(self.by["QF-9002"].codes, {"LINES_DONT_ADD_UP"})
        for n in ("QF-9001", "QF-9002"):
            self.assertEqual(self.by[n].mismatches[0].owner, "vendor")

    def test_note_says_what_is_wrong_and_asks_for_a_revised_invoice(self):
        f, msg = self.note("QF-9002")
        body = msg.get_content()
        self.assertEqual(msg["To"], "ap.agent.demo+quillfeather@example.com")
        self.assertEqual(msg["Subject"], "Revised invoice requested: QF-9002")
        self.assertIn(f.what, body)
        self.assertIn("Could you reply with a revised invoice?", body)
        self.assertIn("Maya, AP team, Halbrook", body)
        self.assertNotIn("Prototype demo", body)   # a vendor email reads like one
        self.assertTrue(body.rstrip().endswith("Maya, AP team, Halbrook"))

    def test_note_follows_the_copy_rules(self):
        for n in ("QF-9001", "QF-9002"):
            _, msg = self.note(n)
            self.assertEqual(rails.copy_problems(msg["Subject"] + msg.get_content()), [])

    def test_note_points_to_the_original_email_and_is_marked_as_the_agents_own(self):
        _, msg = self.note("QF-9001")
        self.assertEqual(msg["In-Reply-To"], "<msg-blank-date@ap-agent-seed.example>")
        parsed = email.message_from_bytes(msg.as_bytes())
        self.assertTrue(vendor_notes.is_agent_note(dict(parsed.items())))
        self.assertFalse(vendor_notes.is_agent_note({"From": "billing@quillfeather-fasteners.example"}))


class Decisions(unittest.TestCase):
    def setUp(self):
        self.s, self.results = with_broken_invoices()
        self.rows = decisions.rows_for(self.results, self.s)
        self.mid = {r.invoice_number: r.message_id for r in self.results}

    def apply(self, inbox):
        choices = {self.mid[n]: MAYA for n in ("QF-9001", "QF-9002")}
        return decisions.apply(self.rows, choices, self.results, self.s, inbox=inbox)[0]

    def test_approve_on_a_vendor_mismatch_makes_an_email(self):
        effects = self.apply(INBOX)
        self.assertEqual([(e.kind, e.invoice_number, e.to) for e in effects],
                         [("send_note", "QF-9001", "ap.agent.demo+quillfeather@example.com"),
                          ("send_note", "QF-9002", "ap.agent.demo+quillfeather@example.com")])
        self.assertTrue(all(e.email is not None for e in effects))
        self.assertEqual(effects[0].text, "Emailed Quillfeather Fasteners for a revised invoice "
                                          "(ap.agent.demo+quillfeather@example.com)")

    def test_without_the_inbox_the_note_is_drafted_not_sent(self):
        effects = self.apply(None)
        self.assertTrue(all(e.email is None and "Not sent" in e.text for e in effects))

    def test_reject_sends_nothing(self):
        effects, _ = decisions.apply(self.rows, {self.mid["QF-9001"]: {**MAYA, "choice": "reject"}},
                                     self.results, self.s, inbox=INBOX)
        self.assertEqual([e.kind for e in effects], ["handled_by_person"])


class Delivery(unittest.TestCase):
    def setUp(self):
        s, results = with_broken_invoices()
        rows = decisions.rows_for(results, s)
        mid = {r.invoice_number: r.message_id for r in results}
        choices = {mid["QF-9001"]: MAYA, mid["TH-4422"]: MAYA, mid["QF-2291"]: MAYA}
        self.effects, _ = decisions.apply(rows, choices, results, s, inbox=INBOX)
        self.google = mock.MagicMock()
        self.google.inbox_address.return_value = INBOX

    def test_only_vendor_notes_are_emailed(self):
        sent = vendor_notes.deliver(self.effects, self.google)
        self.assertEqual([e.invoice_number for e in sent], ["QF-9001"])
        self.assertEqual(self.google.send_email.call_count, 1)
        raw = self.google.send_email.call_args.args[0]
        self.assertNotIn("=", raw.rstrip("="))  # urlsafe base64, as Gmail wants

    def test_address_is_checked_again_right_before_sending(self):
        self.google.inbox_address.return_value = "someone.else@gmail.com"
        with self.assertRaises(rails.RailError):
            vendor_notes.deliver(self.effects, self.google)
        self.google.send_email.assert_not_called()

    def test_a_tampered_address_is_refused(self):
        note = next(e for e in self.effects if e.email is not None)
        del note.email["To"]
        note.email["To"] = "invoices@quillfeather-fasteners.example"
        with self.assertRaises(rails.RailError):
            vendor_notes.deliver(self.effects, self.google)
        self.google.send_email.assert_not_called()


if __name__ == "__main__":
    unittest.main()
