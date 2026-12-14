"""The run log behind the dashboard: counts, errors, Claude cost and the answer key, for every run."""
import dataclasses
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import chat as chat_mod, runlog, usage  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_inbox import FakeClaude, FakeGmail  # noqa: E402
from tests.test_chat import ScriptedClaude, text  # noqa: E402


def priced(claude, input_tokens=3000, output_tokens=500):
    """Give the fake Claude's answers the usage a real answer carries."""
    create = claude.create

    def with_usage(**kw):
        r = create(**kw)
        r.model = "claude-opus-5-5"
        r.usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return r
    claude.beta = SimpleNamespace(messages=SimpleNamespace(create=with_usage))
    return claude


class Cost(unittest.TestCase):
    def test_list_prices_per_million_tokens(self):
        counts = {"input": 1_000_000, "output": 1_000_000, "cache_read": 1_000_000, "cache_write": 0}
        self.assertEqual(usage.cost("claude-opus-5-5", counts), Decimal("24.20"))

    def test_one_read_of_3000_in_and_500_out_costs_two_cents_and_two_tenths(self):
        counts = {"input": 3000, "output": 500, "cache_read": 0, "cache_write": 0}
        self.assertEqual(usage.cost("claude-opus-5-5", counts), Decimal("0.022"))

    def test_a_model_with_no_price_here_has_no_cost_not_a_guess(self):
        self.assertIsNone(usage.cost("claude-unknown-1", {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0}))

    def test_calls_outside_a_meter_are_not_counted(self):
        r = SimpleNamespace(model="claude-opus-5-5", usage=SimpleNamespace(input_tokens=10, output_tokens=0))
        self.assertEqual(usage.add("read", r, "claude-opus-5-5")["input"], 10)


class LocalRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LocalStore(folder=self.tmp.name)
        self.store.reset()

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_run_adds_one_row_with_its_own_counts(self):
        run_mod.run(self.store, "2026-12-11")
        run_mod.run(self.store, "2026-12-16")
        rows = self.store.load_runs()
        self.assertEqual([r["as_of"] for r in rows], ["2026-12-11", "2026-12-16"])
        first = rows[0]
        self.assertEqual((first["received"], first["logged"], first["matched"], first["held"], first["waiting"]),
                         (20, 20, 10, 10, 0))
        self.assertIsNone(first["error"])
        self.assertEqual(first["claude"]["calls"], 0)  # local files: nothing read by Claude
        self.assertEqual(first["claude"]["cost_usd"], "0.000000")

    def test_the_seed_run_misses_nothing_and_raises_no_false_alarm(self):
        for as_of in ("2026-12-11", "2026-12-16"):
            run_mod.run(self.store, as_of)
        for row in self.store.load_runs():
            key = row["answer_key"]
            self.assertEqual((key["checked"], key["expected"], key["caught"]), (20 if row["as_of"] == "2026-12-11" else 21, 12, 12))
            self.assertEqual((key["missed"], key["false_alarms"]), ([], []))

    def test_a_looser_rule_shows_up_as_a_missed_mismatch(self):
        s = self.store.load_settings()
        loose = dataclasses.replace(s, rules=dataclasses.replace(s.rules, price_tolerance_pct=Decimal("10")))
        self.store.load_settings = lambda: loose
        run_mod.run(self.store, "2026-12-11")
        missed = self.store.load_runs()[0]["answer_key"]["missed"]
        self.assertEqual({(m["invoice_number"], m["type"]) for m in missed},
                         {("TH-4422", "Price above the PO"), ("TH-4430", "Price above the PO")})

    def test_a_run_that_stops_is_logged_as_a_run_with_an_error(self):
        def broken():
            raise ValueError("Settings Doc unreadable")
        self.store.load_settings = broken
        with self.assertRaises(ValueError):
            run_mod.run(self.store, "2026-12-11")
        [row] = self.store.load_runs()
        self.assertEqual(row["error"], "ValueError: Settings Doc unreadable")
        self.assertNotIn("matched", row)

    def test_an_invoice_added_live_is_counted_not_scored(self):
        from apagent import new_invoice
        s = self.store.load_settings()
        inv = new_invoice.make(self.store.load("2026-12-11"), s.client_name, "2026-12-11", "Lumenford")
        self.store.add_invoice(inv)
        run_mod.run(self.store, "2026-12-11")
        self.assertEqual(self.store.load_runs()[0]["answer_key"]["not_in_key"], [inv["invoice_number"]])

    def test_a_reset_clears_the_log(self):
        run_mod.run(self.store, "2026-12-11")
        self.store.reset()
        self.assertEqual(self.store.load_runs(), [])
        self.assertFalse((Path(self.tmp.name) / "runs.json").exists())

    def test_the_answer_key_was_written_by_hand_not_from_the_agent(self):
        key = json.loads(runlog.ANSWER_KEY.read_text())
        self.assertIn("not from the agent's output", key["about"])
        self.assertEqual(len(key["emails"]), 21)


class ReadingCost(unittest.TestCase):
    """Live mode: each PDF is read by Claude once. The run pays for new reads, and a rerun still knows
    what each PDF cost the first time, so cost per case is the same on every run."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.claude = priced(FakeClaude())
        self.store = GoogleStore(google=FakeGmail(), claude=self.claude, cache_dir=Path(self.tmp.name))
        self.store.reset()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_first_run_pays_for_20_reads_and_a_rerun_pays_nothing(self):
        run_mod.run(self.store, "2026-12-11")
        run_mod.run(self.store, "2026-12-11")
        first, second = self.store.load_runs()
        self.assertEqual((first["claude"]["calls"], first["claude"]["input"], first["claude"]["cost_usd"]),
                         (20, 60000, "0.440000"))
        self.assertEqual(first["reads"], {"new": 20, "cached": 0, "first_read_usd": "0.440000"})
        self.assertEqual((second["claude"]["calls"], second["claude"]["cost_usd"]), (0, "0.000000"))
        self.assertEqual(second["reads"], {"new": 0, "cached": 20, "first_read_usd": "0.440000"})

    def test_an_old_cache_file_without_a_cost_says_unknown_not_zero(self):
        run_mod.run(self.store, "2026-12-11")
        for f in Path(self.tmp.name).glob("*.json"):
            f.write_text(json.dumps(json.loads(f.read_text())["_fields"]))
        run_mod.run(self.store, "2026-12-11")
        self.assertIsNone(self.store.load_runs()[-1]["reads"]["first_read_usd"])


class ChatCost(unittest.TestCase):
    def test_each_chat_answer_adds_a_chat_row_with_its_cost(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = LocalStore(folder=tmp.name)
        store.reset()
        answer = text("Hi")
        answer.model = "claude-opus-5-5"
        answer.usage = SimpleNamespace(input_tokens=2000, output_tokens=100)
        chat = chat_mod.Chat(ScriptedClaude(answer), lambda: store, lambda as_of: "ran")
        chat.reply("c1", "hello")
        [row] = store.load_runs()
        self.assertEqual((row["kind"], row["claude"]["calls"], row["claude"]["cost_usd"]), ("chat", 1, "0.010000"))


if __name__ == "__main__":
    unittest.main()
