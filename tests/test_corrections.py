"""the launch plan, first two steps: the team corrects an action in Slack, and the agent proposes a rule change.
Fixed text, no model call. The agent never changes a rule itself, and a reset clears the corrections."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import corrections, layout, rails  # noqa: E402
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_slack import FakeSlack  # noqa: E402
from tests.test_step2 import FakeGoogle  # noqa: E402

MAYA = "U0DEMOMAYA"
PROPOSAL_TH = ("Rule change to approve for \"Price above the PO\": the team didn't take the suggested action 2 times. "
               "{said} The AP lead and Finance IT turn this into a rule, test it on past invoices and decide. Nothing changes "
               "until they update the Settings Doc.")
NO_REASON = "No reasons were given."
FIRST = ("Maya didn't take the suggested action on {inv} and gave no reason, so there's nothing to learn from it yet. "
         "No rule has changed. If the team overrules \"{kind}\" once more, the agent will propose a rule change for the "
         "AP lead and Finance IT to approve.")
SECOND_TH = ("Maya didn't take the suggested action on TH-4430 and gave no reason, so there's nothing to learn from it "
             "yet. No rule has changed. That's 2 times for \"Price above the PO\", so the agent proposes a rule change "
             "below.")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.slack = FakeSlack()
        self.store = self.make_store()
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run)
        self.agent.command("")
        self.top = self.slack.posts[0].ts

    def make_store(self):
        return LocalStore(folder=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def key(self, number, code=None):
        return next(k for k, c in self.agent.cards.items()
                    if c.result.invoice_number == number and (code is None or c.finding.code == code))

    def thread_texts(self):
        return [p.text for p in self.slack.posts if p.thread_ts == self.top]


class TheLog(Base):
    def test_a_reject_is_logged_as_one_row_with_every_field(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        [row] = self.store.load_corrections()
        self.assertEqual(row, {"date": "2026-12-11", "invoice_number": "TH-4422",
                               "check": "Price and currency (invoice vs PO)", "mismatch_type": "Price above the PO",
                               "suggested_action": "Ask owner which currency or price is correct",
                               "did": "Rejected", "by": "Maya", "note": "", "reason": "", "to": "person",
                               "draft": row["draft"]})
        self.assertTrue(row["draft"].startswith("Hi Luis, could you please help with invoice TH-4422"))

    def test_an_approve_after_editing_the_note_is_logged_with_the_note(self):
        key = self.key("TH-4422")
        self.agent.save_draft(key, "Hi Luis, Tindlewood says the new price list applies. Please confirm. Maya")
        self.agent.card_click(key, "approve", MAYA)
        [row] = self.store.load_corrections()
        self.assertEqual((row["did"], row["note"]),
                         ("Edited the note", "Hi Luis, Tindlewood says the new price list applies. Please confirm. Maya"))

    def test_a_plain_approve_is_not_a_correction(self):
        self.agent.card_click(self.key("TH-4422"), "approve", MAYA)
        self.agent.card_click(self.key("PG-3290"), "approve", MAYA)
        self.assertEqual(self.store.load_corrections(), [])
        self.assertFalse(any(t.startswith("Noted: ") for t in self.thread_texts()))

    def test_ready_to_post_clicks_are_not_corrections(self):
        [(ts, state)] = list(self.agent.ready_msgs.items())
        self.agent.post_click(ts, state.results[0].message_id, "reject", MAYA)
        self.assertEqual(self.store.load_corrections(), [])

    def test_the_log_is_its_own_file_in_the_run_folder(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        path = Path(self.tmp.name) / "corrections.json"
        self.assertEqual(len(json.loads(path.read_text())), 1)
        self.assertNotIn("did", json.dumps(self.store.load_entries()))


class GaurangsEdit(unittest.TestCase):
    """The FP-5534 note as Gaurang rewrote it on Dec 12: the template now writes it the same way."""

    def test_the_missing_po_note_reads_as_he_wrote_it(self):
        from apagent import notes, settings as settings_mod
        from tests.test_match import run
        r = run()["FP-5534"]
        self.assertEqual(notes.draft(r.mismatches[0], r, settings_mod.load()),
                         "Hi Luis, could you please help with invoice FP-5534 from Fernhollow Packaging? There's no PO "
                         "number on the invoice. Likely PO: PO-10410, the only open Fernhollow Packaging PO with these "
                         "items. Can you confirm PO-10410 is the right PO? Thanks!")


class TheCount(Base):
    def test_the_reply_counts_corrections_for_that_mismatch_type(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        self.assertEqual(self.thread_texts()[-1], FIRST.format(inv="TH-4422", kind="Price above the PO"))
        self.agent.card_click(self.key("QF-2311"), "reject", MAYA)  # another type: its own count
        self.assertEqual(self.thread_texts()[-1], FIRST.format(inv="QF-2311", kind="PO is closed"))
        self.agent.card_click(self.key("TH-4430", "PRICE_ABOVE"), "reject", MAYA)
        self.assertIn(SECOND_TH, self.thread_texts())

    def test_the_count_carries_across_runs(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        self.agent.forget()
        self.agent.command("")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4430"
                   and c.finding.code == "PRICE_ABOVE")
        self.agent.card_click(key, "reject", MAYA)
        texts = [p.text for p in self.slack.posts]
        self.assertIn(SECOND_TH, texts)
        self.assertIn(PROPOSAL_TH.format(said=NO_REASON), texts)


class TheProposal(Base):
    def test_the_second_overrule_posts_the_proposal_with_the_reasons(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA, reason="Tindlewood's new price list applies")
        self.assertEqual(self.thread_texts()[-1].split(" No rule")[0],
                         "Saved Maya's reason for TH-4422: \"Tindlewood's new price list applies\".")
        self.agent.card_click(self.key("TH-4430", "PRICE_ABOVE"), "reject", MAYA, reason="Same, new price list")
        self.assertEqual(self.thread_texts()[-1], PROPOSAL_TH.format(
            said="Reasons given: \"Tindlewood's new price list applies\" (TH-4422), \"Same, new price list\" (TH-4430)."))

    def test_a_rewritten_note_is_learned_as_wording_and_does_not_count_toward_a_rule(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        key = self.key("TH-4430", "PRICE_ABOVE")
        self.agent.save_draft(key, "Hi Luis, please check the TH-4430 price with Tindlewood. Maya")
        self.agent.card_click(key, "approve", MAYA)
        texts = self.thread_texts()
        self.assertEqual(texts[-1], "Saved Maya's rewrite of the TH-4430 note. The next \"Price above the PO\" note "
                                    "will start from it, and the AP team still checks every one before it goes. No rule "
                                    "has changed.")
        self.assertFalse(any(t.startswith("Rule change to approve") for t in texts))

    def test_a_third_correction_does_not_propose_again(self):
        n, p = corrections.record(self.store, corrections.row("2026-12-11", self.agent.cards[self.key("TH-4422")].result,
                                                              self.agent.cards[self.key("TH-4422")].finding,
                                                              "Rejected", "Maya"))
        self.assertEqual((n, p), (1, None))
        _, p2 = corrections.record(self.store, dict(self.store.load_corrections()[0]))
        _, p3 = corrections.record(self.store, dict(self.store.load_corrections()[0]))
        self.assertEqual((p2 is not None, p3), (True, None))

    def test_the_agent_never_changes_a_rule(self):
        before = self.store.load_settings()
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        self.agent.card_click(self.key("TH-4430", "PRICE_ABOVE"), "reject", MAYA)
        self.assertIn(PROPOSAL_TH.format(said=NO_REASON), self.thread_texts())
        self.assertEqual(self.store.load_settings(), before)

    def test_every_text_follows_the_copy_rules(self):
        row = {"invoice_number": "TH-4422", "mismatch_type": "Price above the PO", "by": "Maya", "did": corrections.REJECTED}
        rails.check_copy([corrections.logged_text(n, row) for n in (1, 2, 3)]
                         + [corrections.logged_text(1, {**row, "reason": "New price list"})]
                         + [corrections.logged_text(1, {**row, "did": corrections.EDITED})]
                         + [corrections.proposal_text("Price above the PO", [row, {**row, "reason": "New list"}])])


class Reset(Base):
    def test_a_reset_clears_the_corrections(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        self.agent.command("reset")
        self.assertEqual(self.store.load_corrections(), [])
        self.assertFalse((Path(self.tmp.name) / "corrections.json").exists())


class InTheSheet(Base):
    def make_store(self):
        self.g = FakeGoogle()
        return GoogleStore(google=self.g)

    def test_corrections_go_to_their_own_tab_and_read_back(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        tab = self.g.tabs["bc_sheet"]["Corrections"]
        self.assertEqual(tab[0], [label for _, label, _ in layout.CORRECTIONS])
        self.assertEqual(tab[1][1:3], ["TH-4422", "Price and currency (invoice vs PO)"])
        self.assertEqual(self.store.load_corrections()[0]["did"], "Rejected")
        self.assertNotIn("Rejected", json.dumps(self.g.tabs["bc_sheet"]["Entries"]))

    def test_a_reset_empties_the_tab(self):
        self.agent.card_click(self.key("TH-4422"), "reject", MAYA)
        self.store.reset()
        self.assertEqual(self.store.load_corrections(), [])


if __name__ == "__main__":
    unittest.main()
