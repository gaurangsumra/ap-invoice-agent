"""A second run, a stranger's click, an edit before a rerun: the cases a live demo hits.

Each test reproduces a scenario from the review of 2026-12-12 and checks it can no longer happen.

    python3 -m unittest tests.test_reruns
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import entries as entries_mod, rails, settings as settings_mod  # noqa: E402
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_slack import approve_each, MAYA, Base, FakeSlack, buttons  # noqa: E402


class StaleReadyToPost(unittest.TestCase):
    """Dec 11 run, the price tolerance goes from 2% to 1% in the Settings Doc, rerun: BS-1182 is now held."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Path(self.tmp.name) / "settings.json"
        self.settings.write_text(settings_mod.DEFAULT_PATH.read_text())
        self.store = LocalStore(folder=Path(self.tmp.name) / "run", settings_path=self.settings)
        self.store.reset()
        self.slack = FakeSlack()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run)

    def tearDown(self):
        self.tmp.cleanup()

    def tolerance(self, pct):
        d = json.loads(self.settings.read_text())
        d["rules"]["price_tolerance_pct"] = pct
        self.settings.write_text(json.dumps(d))

    def test_the_old_message_loses_its_buttons_and_cannot_post_a_now_held_invoice(self):
        self.agent.command("")
        [(old_ts, old)] = list(self.agent.ready_msgs.items())
        bs = next(r for r in old.results if r.invoice_number == "BS-1182")
        self.tolerance("1")
        self.agent.command("")
        self.assertEqual(buttons(self.slack.messages[old_ts]), [])
        self.assertIn("Replaced by a newer run", self.slack.messages[old_ts].blocks[-1]["elements"][0]["text"])
        self.assertIn("earlier run", self.agent.post_click(old_ts, bs.message_id, "approve", MAYA))
        entry = next(e for e in self.store.load_entries() if e["invoice_number"] == "BS-1182")
        self.assertNotEqual(entry["status"], "posted")

    def test_posting_checks_the_entry_on_record_not_the_old_result(self):
        self.agent.command("")
        [(_, old)] = list(self.agent.ready_msgs.items())
        bs = next(r for r in old.results if r.invoice_number == "BS-1182")
        self.tolerance("1")
        run_mod.run(self.store, "2026-12-11")   # the entry on record is now held
        s = self.store.load_settings()
        with self.assertRaises(rails.RailError) as ctx:
            entries_mod.post(self.store.load_entries(), bs, {"choice": "approve", "by": "Maya", "user": MAYA},
                             "2026-12-11", s)
        self.assertIn("cannot post", str(ctx.exception))


class Rerun(Base):
    def test_a_decided_card_is_not_offered_again_and_no_second_note_goes_out(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        self.start()
        notes = [p for p in self.slack.in_channel("procurement") if "TH-4422" in p.text]
        self.assertEqual(len(notes), 1)
        card = self.card_for("TH-4422")
        msg = self.slack.messages[card.ts]
        self.assertEqual(buttons(msg), [])
        self.assertEqual(msg.blocks[-1]["elements"][0]["text"],
                         "Decided in an earlier run: ✓ Sent by Maya · Note to Luis in #procurement · "
                         "<https://slack.example/archives/C_procurement/p22000|See the note>")
        self.assertTrue(self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA).startswith("Already decided"))

    def test_undecided_cards_in_the_older_thread_lose_their_buttons(self):
        self.start()
        old = self.card_for("QF-2311")
        self.start()
        self.assertEqual(buttons(self.slack.messages[old.ts]), [])
        self.assertIn("Replaced by a newer run", self.slack.messages[old.ts].blocks[-1]["elements"][0]["text"])
        new = self.card_for("QF-2311")
        self.assertNotEqual(new.ts, old.ts)
        self.assertEqual([b["text"]["text"] for b in buttons(self.slack.messages[new.ts])], ["Agree, flag it", "Not a problem"])

    def test_open_ready_rows_are_offered_once_not_in_two_messages(self):
        self.start()
        self.start()
        self.assertEqual(len(self.agent.ready_msgs), 1)
        ts, _ = self.ready_msg()
        self.assertIsNone(approve_each(self.agent, ts, MAYA))
        self.assertEqual(len(self.posted()), 10)

    def test_an_edit_made_before_a_rerun_is_not_logged_as_a_correction(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.save_draft(key, "Hi Luis, please call Tindlewood about the price. Thanks, Maya", MAYA)
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        self.assertEqual(self.store.load_corrections(), [])
        [row] = [r for r in self.store.load_audit() if r["Action"] == "Sent the note"]
        self.assertIn("Words sent: Hi Luis, could you please help with invoice TH-4422", row["Details"])

    def test_a_draft_cannot_change_after_its_card_is_decided(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.card_click(key, "approve", MAYA)
        self.assertTrue(self.agent.save_draft(key, "Hi Luis, a late edit. Thanks, Maya", MAYA).startswith("Already decided"))


class OnlyTheApTeamDecides(Base):
    def test_a_stranger_cannot_approve_a_mismatch_card_and_it_stays_open(self):
        self.start()
        key = self.key_for("TH-4422")
        reply = self.agent.card_click(key, "approve", "U0STRANGER")
        self.assertIn("Only Maya, AP team can decide card", reply)
        self.assertEqual(self.slack.in_channel("procurement"), [])
        self.assertIsNone(self.card_for("TH-4422").outcome)
        [row] = [r for r in self.store.load_audit() if r["Action"] == "Decision refused"]
        self.assertEqual((row["Slack ID"], row["Invoice"]), ("U0STRANGER", "TH-4422"))
        self.assertIsNone(self.agent.card_click(key, "approve", MAYA))

    def test_a_stranger_cannot_reject_a_ready_row(self):
        self.start()
        ts, state = self.ready_msg()
        mid = self.mid("QF-2291")
        self.assertIn("Only Maya, AP team can decide QF-2291", self.agent.post_click(ts, mid, "reject", "U0STRANGER"))
        self.assertNotIn(mid, state.outcomes)

    def test_the_ap_lead_slack_user_may_decide(self):
        s = self.store.load_settings()
        self.assertIsNone(self.agent._ap_refusal(s.contacts["ap_lead"]["slack_user"], s, "x"))


class Buttons(Base):
    def test_a_wait_on_a_held_invoice_has_no_buttons(self):
        self.start("as of Dec 4")   # TH-4430 arrived Dec 3: held for its price, and its receipt is still awaited
        card = next(c for c in self.agent.cards.values()
                    if c.result.invoice_number == "TH-4430" and c.finding.code.endswith("_WAITING"))
        self.assertEqual(buttons(self.slack.messages[card.ts]), [])

    def test_an_approval_that_sends_nothing_says_so(self):
        self.start()
        self.agent.card_click(self.key_for("QF-2311"), "approve", MAYA)
        self.assertEqual(self.card_for("QF-2311").outcome,
                         "✓ Flagged by Maya · Ask owner to fix their record. Nothing was sent")

    def test_every_card_names_its_check(self):
        from apagent.match import CHECKS
        self.start()
        for c in self.agent.cards.values():
            self.assertEqual(self.slack.messages[c.ts].text.split("\n")[1], f"Check: {CHECKS[c.finding.check]}")


class OneRowOneWrite(Base):
    def test_each_approval_reads_and_writes_entries_once(self):
        self.start()
        ts, _ = self.ready_msg()
        calls = {"load": 0, "save": 0}
        load, save = self.store.load_entries, self.store.save_entries
        self.store.load_entries = lambda: (calls.__setitem__("load", calls["load"] + 1), load())[1]
        self.store.save_entries = lambda e: (calls.__setitem__("save", calls["save"] + 1), save(e))[1]
        self.assertIsNone(approve_each(self.agent, ts, MAYA))
        self.assertEqual(calls, {"load": 10, "save": 10})
        self.assertEqual(len(self.posted()), 10)


class GoogleRetries(unittest.TestCase):
    def test_reads_retry_and_appends_and_sends_never_do(self):
        from tests.test_google_calls import bare_google
        g = bare_google({"bc_sheet": "SID", "audit_sheet": "AU"})
        g.read_tabs("bc_sheet", ["POs"])
        vals = g.sheets.spreadsheets.return_value.values.return_value
        self.assertEqual(vals.batchGet.return_value.execute.call_args.kwargs, {"num_retries": 3})
        g.append_rows("audit_sheet", "Log", [["x"]])
        self.assertEqual(vals.append.return_value.execute.call_args.kwargs, {})
        g.send_email("UkFX")
        self.assertEqual(g.gmail.users.return_value.messages.return_value.send.return_value.execute.call_args.kwargs, {})


if __name__ == "__main__":
    unittest.main()
