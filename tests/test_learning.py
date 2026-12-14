"""The agent learns the team's wording, and asks why when the team doesn't take its suggested action (agreed
2026-12-12). Rules still change only after the AP lead and Finance IT approve.

    python3 -m unittest tests.test_learning
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import learning, notes, settings as settings_mod  # noqa: E402
from tests.test_slack import MAYA, Base  # noqa: E402

REWRITE = ("Hi Luis, quick check on TH-4422 from Tindlewood Hydraulics (PO-10411). They billed $412.00 a unit and the "
           "PO says $396.00, so $192.00 more in total. Could you tell me which price is right? Thanks!")


class Wording(unittest.TestCase):
    def setUp(self):
        from tests.test_match import run
        self.s, self.res = settings_mod.load(), run()

    def draft(self, n):
        r = self.res[n]
        f = next(f for f in r.mismatches if f.code == "PRICE_ABOVE")
        return notes.draft(f, r, self.s)

    def test_a_rewrite_carries_to_another_invoice_with_its_own_facts(self):
        names = ["Luis", "Tindlewood Hydraulics", "Maya"]
        t = learning.template(REWRITE, self.draft("TH-4422"), names)
        out = learning.apply(t, self.draft("TH-4430"), self.draft("TH-4422"), names)
        self.assertEqual(out, "Hi Luis, quick check on TH-4430 from Tindlewood Hydraulics (PO-10416). They billed $335.00 "
                              "a unit and the PO says $310.00, so $500.00 more in total. Could you tell me which price is "
                              "right? Thanks!")

    def test_drafts_that_dont_line_up_keep_the_agents_own_wording(self):
        r = self.res["FP-5534"]
        other = notes.draft(r.mismatches[0], r, self.s)
        t = learning.template(REWRITE, self.draft("TH-4422"), ["Luis", "Tindlewood Hydraulics", "Maya"])
        self.assertIsNone(learning.apply(t, other, self.draft("TH-4422"), ["Luis", "Fernhollow Packaging", "Maya"]))


class InSlack(Base):
    def card(self, n, code="PRICE_ABOVE"):
        return next((k, c) for k, c in self.agent.cards.items() if c.result.invoice_number == n and c.finding.code == code)

    def test_the_next_run_starts_from_the_rewrite_and_says_whose_it_is(self):
        self.start()
        key, _ = self.card("TH-4422")
        self.agent.save_draft(key, REWRITE, MAYA)
        self.agent.card_click(key, "approve", MAYA)
        thread = [p.text for p in self.slack.posts]
        self.assertTrue(any(t.startswith("Saved Maya's rewrite of the TH-4422 note.") for t in thread))
        self.agent.forget()
        self.start()
        key, _ = self.card("TH-4430")
        self.assertEqual(self.agent.drafts[key], REWRITE.replace("TH-4422", "TH-4430").replace("PO-10411", "PO-10416")
                         .replace("$412.00", "$335.00").replace("$396.00", "$310.00").replace("$192.00", "$500.00"))
        head = self.slack.messages[self.agent.draft_messages[key][1]].text.split("\n")[0]
        self.assertEqual(head, "*Draft to Luis, Procurement in #procurement, in Maya's wording from TH-4422:*")
        self.agent.card_click(key, "approve", MAYA)   # sent as learned, not edited: not a correction
        self.assertEqual(len(self.store.load_corrections()), 1)

    def test_the_rewrite_is_used_again_on_the_next_run(self):
        self.start()
        key, _ = self.card("TH-4422")
        self.agent.save_draft(key, REWRITE, MAYA)
        self.agent.card_click(key, "approve", MAYA)
        self.agent.forget()
        self.start()
        key, _ = self.card("TH-4430")
        self.assertIn("quick check on TH-4430", self.agent.drafts[key])


class WhyBox(Base):
    def test_dont_send_opens_the_why_box(self):
        self.start()
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4422")
        self.assertIsNone(self.agent.open_reason("trig", key))
        view = self.slack.views[-1]
        self.assertEqual((view["callback_id"], view["private_metadata"], view["title"]["text"]),
                         ("reject_reason", key, "Don't send"))
        self.assertEqual(view["blocks"][0]["label"]["text"], "What should the agent have done instead?")
        self.assertTrue(view["blocks"][0]["optional"])

    def test_not_a_problem_box_and_the_reason_is_saved_and_said(self):
        self.start()
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "PG-3290")
        self.agent.open_reason("trig", key)
        self.assertEqual(self.slack.views[-1]["title"]["text"], "Not a problem")
        self.agent.card_click(key, "reject", MAYA, reason="It's the copy we already posted, ignore it")
        [row] = self.store.load_corrections()
        self.assertEqual(row["reason"], "It's the copy we already posted, ignore it")
        said = [p.text for p in self.slack.posts if p.text.startswith("Saved Maya's reason for PG-3290")]
        self.assertEqual(len(said), 1)

    def test_a_decided_card_doesnt_open_the_box(self):
        self.start()
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4422")
        self.agent.card_click(key, "approve", MAYA)
        self.assertTrue(self.agent.open_reason("trig", key).startswith("Already decided"))


if __name__ == "__main__":
    unittest.main()
