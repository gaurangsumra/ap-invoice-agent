"""Sender check: a known vendor's name from an address that is not on record is held, never ready in that run.
No note is drafted and the agent never writes to the unrecognized address. Every other check still runs."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import runlog, settings as settings_mod, settings_doc  # noqa: E402
from apagent.match import HELD, READY  # noqa: E402
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import GoogleStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_inbox import FakeClaude, FakeGmail  # noqa: E402
from tests.test_match_edges import one, reprice, seed_invoice  # noqa: E402
from tests.test_slack import MAYA, FakeSlack, buttons  # noqa: E402

LOOKALIKE = "billing@fernholow-packaging.example"
ON_RECORD = "billing@fernhollow-packaging.example"
BANK_ON_RECORD = "****1946"   # Fernhollow's account on record. FP-5541 also asks for payment to ****7302


def sender_only(inv):
    """FP-5541 with the bank account on record, so the sender check is the only signal left."""
    inv["bank_account"] = BANK_ON_RECORD
    return inv


class Lookalike(unittest.TestCase):
    def test_how_close_a_sender_is_to_the_address_on_record(self):
        from apagent.match import lookalike_gap
        self.assertEqual(lookalike_gap(LOOKALIKE, ON_RECORD), 'one letter off the address on record (an "l" is missing)')
        self.assertEqual(lookalike_gap("billing@fernhollow-packagng.example", ON_RECORD),
                         'one letter off the address on record (an "i" is missing)')
        self.assertEqual(lookalike_gap("billing@fernhol1ow-packaging.example", ON_RECORD),
                         'one letter off the address on record ("1" in place of "l")')
        self.assertIsNone(lookalike_gap("ap@another-vendor.example", ON_RECORD))
        self.assertIsNone(lookalike_gap(LOOKALIKE, "no address"))

    def test_a_sender_that_is_nothing_like_the_record_keeps_the_plain_line(self):
        inv = sender_only(seed_invoice("FP-5541"))
        inv["email"]["from"] = "Fernhollow Packaging <pay@totally-different.example>"
        self.assertEqual(one(inv).mismatches[0].what, "Sender address is not on record for Fernhollow Packaging")


class TheCheck(unittest.TestCase):
    def test_the_lookalike_seed_email_is_held_with_the_card_text(self):
        r = one(seed_invoice("FP-5541"))
        self.assertEqual((r.posting, r.codes, r.vendor_id), (HELD, {"SENDER_NOT_ON_RECORD", "BANK_DETAILS_CHANGED"}, "V104"))
        f = r.mismatches[0]
        self.assertEqual(f.what, 'Lookalike sender, one letter off the address on record (an "l" is missing)')
        self.assertEqual(f.why, f"Came from {LOOKALIKE}. On record: {ON_RECORD}.")
        self.assertEqual(f.action, "Call the vendor on the number on record before any reply")
        self.assertEqual((f.check_name, f.owner, f.draft_note), ("Duplicate or unknown sender", "ap_team", False))

    def test_the_same_invoice_from_the_address_on_record_passes(self):
        inv = sender_only(seed_invoice("FP-5541"))
        inv["email"]["from"] = f"Fernhollow Packaging <{ON_RECORD}>"
        self.assertEqual(one(inv).posting, READY)

    def test_no_sender_address_keeps_the_match_by_name(self):
        inv = sender_only(seed_invoice("FP-5541"))
        inv["email"]["from"] = ""
        self.assertEqual(one(inv).posting, READY)

    def test_a_bare_lookalike_address_is_still_held(self):
        inv = sender_only(seed_invoice("FP-5541"))
        inv["email"]["from"] = LOOKALIKE   # no display name, no angle brackets
        r = one(inv)
        self.assertEqual((r.posting, r.codes), (HELD, {"SENDER_NOT_ON_RECORD"}))

    def test_a_bare_address_on_record_passes(self):
        inv = sender_only(seed_invoice("FP-5541"))
        inv["email"]["from"] = ON_RECORD.upper()
        self.assertEqual(one(inv).posting, READY)

    def test_every_other_check_still_runs(self):
        inv = reprice(sender_only(seed_invoice("FP-5541")), "3.50")
        self.assertEqual(one(inv).codes, {"SENDER_NOT_ON_RECORD", "PRICE_ABOVE"})

    def test_it_is_a_mismatch_type_owned_by_the_ap_team(self):
        self.assertIn(("sender_not_on_record", "Sender not on record", ["SENDER_NOT_ON_RECORD"]),
                      settings_mod.MISMATCH_TYPES)
        self.assertEqual(json.loads((ROOT / "config" / "settings.json").read_text())["owners"]["sender_not_on_record"],
                         "ap_team")
        tables = settings_doc.tables_for(json.loads((ROOT / "config" / "settings.json").read_text()))
        self.assertIn(["Sender not on record", "AP team"], [row for t in tables for row in t])
        self.assertEqual(settings_mod.load().owners["SENDER_NOT_ON_RECORD"], "ap_team")


class InSlack(unittest.TestCase):
    """The card on the live path (stand-in Gmail): Approve and Reject like the Duplicate card, no draft, no email."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.slack = FakeSlack()
        self.g = FakeGmail()
        self.store = GoogleStore(google=self.g, claude=FakeClaude(), cache_dir=Path(self.tmp.name))
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run,
                                inbox_address=self.g.inbox_address)
        self.agent.command("")
        self.key, self.card = next((k, c) for k, c in self.agent.cards.items() if c.result.invoice_number == "FP-5541")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_card_has_no_draft_and_the_duplicate_cards_buttons(self):
        self.assertFalse(self.card.draft)
        self.assertNotIn(self.key, self.agent.draft_messages)
        msg = self.slack.messages[self.card.ts]
        self.assertEqual([b["action_id"] for b in buttons(msg)], ["card_approve", "card_reject"])
        dup = next(c for c in self.agent.cards.values() if c.result.invoice_number == "PG-3290")
        self.assertEqual([b["action_id"] for b in buttons(self.slack.messages[dup.ts])], ["card_approve", "card_reject"])
        self.assertIn(f"Came from {LOOKALIKE}. On record: {ON_RECORD}.", msg.blocks[1]["text"]["text"])

    def test_approve_never_writes_to_the_unrecognized_address(self):
        self.agent.card_click(self.key, "approve", MAYA)
        self.assertEqual(self.g.sent, [])
        self.assertFalse(any(LOOKALIKE in str(p.text) for p in self.slack.posts if p.ts != self.card.ts))
        outcome = self.agent.cards[self.key].outcome
        self.assertIn("✓ Flagged by Maya · Call the vendor on the number on record before any reply. Nothing was sent", outcome)

    def test_it_never_reaches_ready_to_post(self):
        [(ts, state)] = list(self.agent.ready_msgs.items())
        self.assertNotIn("FP-5541", [r.invoice_number for r in state.results])


class AnswerKey(unittest.TestCase):
    def test_the_answer_key_scores_it_as_caught(self):
        r = one(seed_invoice("FP-5541"))
        score = runlog.score([r], runlog.load_key())
        self.assertEqual((score["checked"], score["expected"], score["caught"], score["missed"]), (1, 2, 2, []))
        self.assertEqual(score["emails"][0]["flagged"], ["Bank details changed", "Sender not on record"])


if __name__ == "__main__":
    unittest.main()
