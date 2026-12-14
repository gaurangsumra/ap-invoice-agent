"""The demo's two batches (agreed 2026-12-12): "reconcile last week's invoices" shows the four mismatch stories,
"now go beyond last week" picks up the rest, and the first thread keeps working.

    python3 -m unittest tests.test_periods
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import commands, data_io, periods  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_slack import approve_each, MAYA, Base, buttons  # noqa: E402

RECENT = {"QF-2304", "MB-7735",                                                  # matched
          "FP-5534", "TH-4422", "LE-0944", "FP-5541"}                              # the four stories
OLDER = {"QF-2291", "MB-7713", "FP-5520", "LE-0918", "PG-3307", "TH-4410", "BS-1182", "MB-7720",   # matched
         "PG-3290", "QF-2311", "PG-3315", "BS-1195", "LE-0931", "TH-4430"}         # the rest


class Words(unittest.TestCase):
    def test_last_week_and_before_last_week(self):
        for text, period in [("last week", "recent"), ("last 7 days", "recent"), ("this week", "recent"),
                             ("before last week", "older"), ("beyond last week", "older"), ("older", "older"),
                             ("", None), ("run", None)]:
            with self.subTest(text=text):
                cmd = commands.parse(text)
                self.assertEqual((cmd.kind, cmd.period), ("run", period))

    def test_a_period_and_a_date_together(self):
        cmd = commands.parse("last week as of Dec 16")
        self.assertEqual((cmd.kind, cmd.period, cmd.as_of), ("run", "recent", "2026-12-16"))
        cmd = commands.parse("as of Dec 14 before last week")
        self.assertEqual((cmd.kind, cmd.period, cmd.as_of), ("run", "older", "2026-12-14"))

    def test_other_commands_are_unchanged(self):
        self.assertEqual(commands.parse("reset").kind, "reset")
        self.assertEqual(commands.parse("new invoice lumenford qty 200").kind, "new_invoice")
        self.assertIn("last week", commands.HELP)


class Batches(unittest.TestCase):
    def test_on_dec_11_the_last_7_days_hold_the_four_stories(self):
        inv = data_io.load_seed()["invoices"]
        self.assertEqual({i["invoice_number"] for i in periods.select(inv, "2026-12-11", "recent")}, RECENT)
        self.assertEqual({i["invoice_number"] for i in periods.select(inv, "2026-12-11", "older")}, OLDER)
        self.assertEqual(len(periods.select(inv, "2026-12-11", None)), 20)

    def test_labels(self):
        self.assertEqual(periods.label("2026-12-11", "recent"), "last 7 days, Dec 5 to Dec 11")
        self.assertEqual(periods.label("2026-12-11", "older"), "received before Dec 5")
        self.assertEqual(periods.label("2026-12-11", None), "")

    def test_an_invoice_that_arrives_after_the_run_date_is_not_in_it(self):
        inv = data_io.load_seed()["invoices"]
        self.assertEqual({i["invoice_number"] for i in periods.select(inv, "2026-12-04", None)}, OLDER)


class InSlack(Base):
    def test_last_week_shows_four_invoices_on_four_cards(self):
        self.start("last week")
        top = self.slack.posts[0].text.split("\n")[0]
        self.assertEqual(top, "Halbrook AP run · Run date: Fri, Dec 11 · Scope: last 7 days, Dec 5 to Dec 11 · "
                              "6 invoices: 2 matched, 4 with mismatches")
        self.assertEqual(sorted((c.result.invoice_number, c.finding.code) for c in self.agent.cards.values()), [
            ("FP-5534", "MISSING_PO"), ("FP-5541", "SENDER_NOT_ON_RECORD"),   # one card, both phishing signals
            ("LE-0944", "UNREADABLE"), ("TH-4422", "PRICE_ABOVE")])
        self.assertTrue(self.slack.posts[-1].text.startswith("*Ready to post (2)*"))
        row = self.store.load_runs()[-1]
        self.assertEqual((row["period"], row["received"], row["matched"]),
                         ("last 7 days, Dec 5 to Dec 11", 6, 2))

    def test_then_before_last_week_adds_a_second_thread_and_the_first_keeps_working(self):
        self.start("last week")
        first = {k: c.ts for k, c in self.agent.cards.items()}
        self.start("before last week")
        self.assertTrue(any("received before Dec 5" in p.text for p in self.slack.posts))
        for key, ts in first.items():
            self.assertNotEqual(buttons(self.slack.messages[ts]), [], key)   # untouched by the second run
        older = {c.result.invoice_number for c in self.agent.cards.values() if c.ts not in first.values()}
        self.assertEqual(len(first), 4)
        self.assertEqual(older, {"PG-3290", "QF-2311", "PG-3315", "BS-1195", "LE-0931", "TH-4430"})
        self.assertIsNone(self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA))
        self.assertEqual(len(self.agent.ready_msgs), 2)
        for ts, _ in list(self.agent.ready_msgs.items()):
            self.assertIsNone(approve_each(self.agent, ts, MAYA))
        self.assertEqual(len(self.posted()), 10)   # 2 from last week, 8 from before

    def test_a_plain_run_after_last_week_retires_that_thread_and_covers_everything(self):
        self.start("last week")
        old = self.card_for("TH-4422")
        self.start()
        self.assertEqual(buttons(self.slack.messages[old.ts]), [])
        self.assertEqual(len(self.agent.cards), 11)   # 7 cards for the older 6 invoices, 4 for the four stories

    def test_the_audit_log_names_the_period(self):
        self.start("last week")
        [row] = [r for r in self.store.load_audit() if r["Action"] == "Run finished"]
        self.assertIn("As of 2026-12-11, last 7 days, Dec 5 to Dec 11", row["Details"])

    def test_the_channel_alert_ignores_the_period(self):
        _, data, _, _ = run_mod.run(self.store, "2026-12-16", period="older")
        self.assertEqual(data["quiet_channels"], [{"channel": "Gmail", "day": "2026-12-15"}])


class OnGmail(unittest.TestCase):
    """The LE-0944 story inside "last week": Approve emails the vendor, the revised copy arrives Dec 14."""

    def test_dec_14_last_week_brings_the_revised_copy_ready_to_post(self):
        import tempfile
        from apagent.slack_agent import SlackAgent
        from apagent.store import GoogleStore
        from tests.test_inbox import FakeClaude, FakeGmail
        from tests.test_slack import FakeSlack
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        g, slack = FakeGmail(), FakeSlack()
        store = GoogleStore(google=g, claude=FakeClaude(), cache_dir=Path(tmp.name))
        store.reset()
        agent = SlackAgent(slack, lambda: store, "#ap-agent", run_mod.run, inbox_address=g.inbox_address)
        agent.command("last week")
        key = next(k for k, c in agent.cards.items() if c.result.invoice_number == "LE-0944")
        agent.card_click(key, "approve", MAYA)
        self.assertEqual(len(g.sent), 1)
        agent.command("last week as of Dec 14")
        [(_, state)] = list(agent.ready_msgs.items())
        self.assertIn("LE-0944", [r.invoice_number for r in state.results])


class OneThread(Base):
    """Asked in a chat thread, both batches land in that thread, one after the other."""

    def test_two_runs_asked_in_one_thread_post_into_it(self):
        self.agent.reply_to = ("C_ap-agent", "100.000")
        reply = self.agent.run_for_chat("2026-12-11", "recent")
        self.agent.run_for_chat("2026-12-11", "older")
        self.agent.reply_to = None
        self.assertTrue(reply.startswith("Done, posted below in this thread: Halbrook AP run"))
        self.assertTrue(all(p.thread_ts == "100.000" for p in self.slack.posts if p.channel == "C_ap-agent"))
        tops = [p.text.split("\n")[0] for p in self.slack.posts if p.text.startswith("Halbrook AP run")]
        self.assertEqual(len(tops), 2)
        self.assertIn("Scope: last 7 days", tops[0])
        self.assertIn("Scope: received before Dec 5", tops[1])
        self.assertTrue(all(c.thread_ts == "100.000" for c in self.agent.cards.values()))

    def test_a_slash_command_run_still_starts_its_own_thread(self):
        self.start("last week")
        self.assertIsNone(self.slack.posts[0].thread_ts)


class InChat(unittest.TestCase):
    def test_the_run_tool_passes_the_period(self):
        from apagent import chat as chat_mod
        calls = []
        chat = chat_mod.Chat(None, lambda: None, lambda as_of, period=None: calls.append((as_of, period)) or "ok")
        chat.tool("run_agent", {"period": "recent"}, "c")
        chat.tool("run_agent", {}, "c")
        self.assertEqual(calls, [("2026-12-11", "recent"), ("2026-12-11", None)])


if __name__ == "__main__":
    unittest.main()
