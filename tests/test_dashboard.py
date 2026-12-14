"""The dashboard: served on this Mac only, reads the run log, changes nothing."""
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import dashboard, rails  # noqa: E402
from apagent.store import LocalStore  # noqa: E402
import run as run_mod  # noqa: E402


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = LocalStore(folder=cls.tmp.name)
        cls.store.reset()
        run_mod.run(cls.store, "2026-12-11")
        cls.server = dashboard.start(lambda: cls.store, port=0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.read().decode()

    def test_the_page_is_served(self):
        status, html = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("<title>AP Agent Dashboard</title>", html)
        self.assertIn("<h1>Halbrook AP Agent dashboard</h1>", html)

    def test_runs_json_is_the_run_log(self):
        _, body = self.get("/runs.json")
        data = json.loads(body)
        self.assertEqual(data["runs"], self.store.load_runs())
        self.assertEqual(data["runs"][0]["matched"], 10)

    def test_it_listens_on_this_mac_only(self):
        self.assertEqual(dashboard.HOST, "127.0.0.1")
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_there_is_nothing_to_post_to(self):
        req = urllib.request.Request(self.base + "/runs.json", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 501)

    def html(self):
        return dashboard.PAGE.read_text()

    def test_sections_top_to_bottom(self):
        html = self.html()
        order = ["<h1>Halbrook AP Agent dashboard</h1>", "<h2>KPIs vs target</h2>",
                 "<h2>Effort and Cost, latest run (Estimate)</h2>", "<h2>Counter metrics, latest run</h2>", "<h2>Runs</h2>"]
        self.assertEqual(sorted(order, key=html.index), order)

    def test_the_kpi_tiles_and_their_targets(self):
        html = self.html()
        row = html[html.index("<h2>KPIs vs target</h2>"):html.index("<h2>Effort and Cost")]
        tiles = [("k-scope", "lime", "SCOPE<sup>1</sup>", "automation rate", "Target 80%"),
                 ("k-value", "lime", "VALUE<sup>1</sup>", "human hours saved", "Target 165 hours a month"),
                 ("k-accuracy", "", "ACCURACY", "mismatches identified", "Target 100%"),
                 ("k-reliability", "", "RELIABILITY", "runs without errors", "Target 100%")]   # as on slide 3
        self.assertEqual(sorted([t[0] for t in tiles], key=lambda i: row.index(f'id="{i}"')), [t[0] for t in tiles])
        for tid, color, cap, label, target in tiles:
            cls = "tile lime" if color else "tile"
            self.assertIn(f'<div class="{cls}" id="{tid}"><div class="cap">{cap}</div><div class="big"></div>'
                          f'<div class="lbl">{label}</div><div class="det"></div><div class="bottom"><span>{target}</span>'
                          f'<span class="pill"></span></div></div>', row)
        self.assertIn("<sup>1</sup> Scope and value KPIs to be aligned once the W1 baseline is set", html)
        self.assertIn('"On target" : "Below target"', html)

    def test_effort_and_cost_counter_metrics_and_runs(self):
        html = self.html()
        for text in ("Manual invoice processing today", "Invoice processing with AP Agent", '<span class="tag human">Human</span>',
                     '<span class="tag agent">Agent</span>', "Savings, latest run", "Estimates as per current assumptions",
                     "DUPLICATE OR FAKE INVOICE", "duplicate or fake postings", "flagged and held before posting",
                     "Target 0 in weekly check", "INVOICE MISSED", "invoices missed", "Target 0 in daily check",
                     "Mismatches flagged, latest run", "Automation rate by run", "Target 80%",
                     "<th>Time</th><th>As of</th><th class=\"num\">Invoices</th><th class=\"num\">Matched</th>",
                     "Mismatches missed</th><th>Error</th><th class=\"num\">Run time</th><th class=\"num\">Model usage (USD)</th>",
                     "No runs yet. Start one from Slack with /ap-run", "Run log not reachable"):
            self.assertIn(text, html)
        self.assertIn("runs.length < 3", html)   # the chart shows from the third run on

    def test_words_that_are_not_on_the_page(self):
        html = self.html()
        low = html.lower()
        for gone in ("need a person", "claude", "by hand", "with the agent", "caught", "week 1", "deck", "dummy",
                     "insights", "prefers-color-scheme", "scorecard", "chip"):
            self.assertNotIn(gone, low, gone)
        self.assertNotIn("$", html.replace("${", ""))   # no dollar sign anywhere the page shows

    def test_page_text_follows_the_copy_rules(self):
        html = self.html()
        body = html[html.index("<main>"):html.index("<script>")]
        rails.check_copy([body])
        self.assertNotIn("exception", html.lower())


class LastWeek(unittest.TestCase):
    """The demo batch: the numbers each section shows."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LocalStore(folder=self.tmp.name)
        self.store.reset()
        run_mod.run(self.store, "2026-12-11", "recent")
        self.p = dashboard.payload(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_effort_and_cost_add_up(self):
        e = self.p["effort"]
        self.assertEqual((e["invoices"], e["hours_manual"], e["hours_agent"], e["hours_saved"]), (6, "4.25", "1.37", "2.88"))
        self.assertEqual((e["cost_manual"], e["cost_agent"], e["cost_saved"]), (102, 33, 69))
        self.assertIsNone(e["per_invoice_usd"])   # local files: no PDF read, so the footnote has no bracket

    def test_accuracy_counts_invoices(self):
        a = self.p["accuracy"]
        self.assertEqual((a["total"], a["flagged"], a["missed"], a["matched_flagged"]), (4, 4, 0, 0))
        self.assertEqual([l["invoice"] for l in a["lines"]], ["FP-5534", "TH-4422", "LE-0944", "FP-5541"])

    def test_value_target_is_165_of_225(self):
        self.assertEqual(self.p["value_target_pct"], 73.3)

    def test_fake_or_duplicate_postings_are_counted_from_the_run(self):
        last = self.p["latest"]
        self.assertEqual((last["duplicate_or_fake_posted"], last["duplicate_or_fake_held"]), (0, 1))

    def test_a_stopped_run_counts_in_reliability_and_the_tiles_keep_the_last_finished_run(self):
        rows = self.store.load_runs() + [{"kind": "run", "at": "2026-12-12T10:00:00-08:00", "as_of": "2026-12-16",
                                          "error": "SettingsError: no Rules table", "seconds": 0.4,
                                          "claude": {"cost_usd": "0"}}]
        self.store.save_runs(rows)
        p = dashboard.payload(self.store)
        self.assertEqual(p["latest"]["as_of"], "2026-12-11")
        self.assertEqual(p["effort"]["invoices"], 6)


class FakeOrDuplicatePosted(unittest.TestCase):
    def test_a_flagged_invoice_with_a_posted_entry_from_its_email_counts(self):
        from apagent import runlog
        from types import SimpleNamespace
        r = SimpleNamespace(codes={"SENDER_NOT_ON_RECORD"}, message_id="m1")
        ok = SimpleNamespace(codes=set(), message_id="m2")
        entries = [{"source_message_id": "m1", "status": "posted"}, {"source_message_id": "m2", "status": "posted"}]
        self.assertEqual(runlog.fake_or_duplicate_posted([r, ok], entries), 1)
        self.assertEqual(runlog.fake_or_duplicate_posted([r], [{"source_message_id": "m1", "status": "unposted"}]), 0)


class BusinessResults(unittest.TestCase):
    """Time returned on the latest run, computed in Python from config/baseline.json."""
    BASE = {"minutes_by_hand_clean": 7.5, "minutes_by_hand_mismatch": 60, "minutes_with_agent_clean": 1,
            "minutes_with_agent_mismatch": 20, "hourly_wage_usd": "24"}

    def test_the_baseline_file_holds_the_agreed_working_assumptions(self):
        b = dashboard.load_baseline()
        self.assertEqual({k: v for k, v in b.items() if not k.startswith("_")}, self.BASE)
        self.assertIn("Estimates from the launch plan", b["_note"])
        self.assertIn("Working assumptions", b["_note"])
        self.assertIn("US median wage for accounting clerks, BLS, May 2025", b["_note"])

    def test_the_dec_11_local_run(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = LocalStore(folder=tmp.name)
        store.reset()
        run_mod.run(store, "2026-12-11")
        b = dashboard.payload(store)["business"]
        self.assertEqual((b["clean"], b["mismatch"]), (10, 10))
        # by hand 10 x 7.5 + 10 x 60 = 675, with the agent 10 x 1 + 10 x 20 = 210, so 465 minutes saved
        self.assertEqual((b["minutes_by_hand"], b["minutes_with_agent"], b["minutes_returned"]), (675, 210, 465))
        # 465 / 60 = 7.75 hours (shown 7.8), 69% of 11.25 hours (shown 11.3), worth 7.75 x 24 = 186.00
        self.assertEqual((b["hours_returned"], b["hours_by_hand"], b["share_pct"], b["worth_usd"]),
                         ("7.8", "11.3", 69, "186.00"))
        # the launch plan layout: hours and staff cost by hand, then with the agent
        self.assertEqual((b["hours_with_agent"], b["cost_by_hand_usd"], b["cost_with_agent_usd"]), ("3.5", "270.00", "84.00"))
        self.assertTrue(b["estimate"])
        # Effort and Cost: hours to 2 decimals and whole dollars, each saving the difference of the two shown
        e = dashboard.payload(store)["effort"]
        self.assertEqual((e["invoices"], e["hours_manual"], e["hours_agent"], e["hours_saved"]), (20, "11.25", "3.50", "7.75"))
        self.assertEqual((e["cost_manual"], e["cost_agent"], e["cost_saved"], e["share_pct"]), (270, 84, 186, 69))
        self.assertEqual((b["logged"], b["received"], b["matched"], b["need_person"]), (20, 20, 10, 10))

    def test_a_run_that_stopped_has_no_result(self):
        self.assertIsNone(dashboard.business({"kind": "run", "error": "ValueError: x"}, self.BASE))

    def test_the_latest_run_counts_not_a_chat_row_after_it(self):
        class S:
            name = "x"
            def load_runs(self):
                return [{"kind": "run", "error": None, "matched": 1, "held": 1, "waiting": 0, "received": 2, "logged": 2},
                        {"kind": "chat", "claude": {}}]
        # one matched (7.5 - 1) and one mismatch (60 - 20): 46.5 minutes, the half minute kept
        self.assertEqual(dashboard.payload(S(), baseline=self.BASE)["business"]["minutes_returned"], 46.5)


if __name__ == "__main__":
    unittest.main()
