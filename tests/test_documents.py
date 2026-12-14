"""Before deciding, the approver can open the invoice, the PO line and the goods receipt rows from the card itself
(agreed 2026-12-12). Each card and each Ready to post row has a Documents line with the three links.

    python3 -m unittest tests.test_documents
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import GoogleStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_inbox import FakeClaude, FakeGmail  # noqa: E402
from tests.test_slack import approve_each, FakeSlack, MAYA  # noqa: E402


class OnGoogle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.g, self.slack = FakeGmail(), FakeSlack()
        self.store = GoogleStore(google=self.g, claude=FakeClaude(), cache_dir=Path(self.tmp.name))
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run,
                                inbox_address=self.g.inbox_address)

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, tab, col, value):
        key = "bc_sheet" if tab == "POs" else "receipts_sheet"
        return [i + 1 for i, r in enumerate(self.g.tabs[key][tab]) if i and r[col] == value]

    def card_text(self, number, code=None):
        c = next(c for c in self.agent.cards.values()
                 if c.result.invoice_number == number and (code is None or c.finding.code == code))
        return self.slack.messages[c.ts].text

    def docs_line(self, text):
        return next(line for line in text.split("\n") if line.startswith("Documents: "))

    def test_a_card_links_the_invoice_the_po_line_and_the_receipt_row(self):
        self.agent.command("last week")
        line = self.docs_line(self.card_text("TH-4422"))
        [po_row] = self.rows("POs", 0, "PO-10411")
        [gr_row] = self.rows("Receipts", 1, "PO-10411")
        self.assertRegex(line, r"^Documents: <https://mail\.google\.com/[^|]+\|Invoice> · ")
        self.assertIn(f"<https://sheets.example/bc_sheet/POs/A{po_row}:L{po_row}|PO-10411>", line)
        self.assertIn(f"<https://sheets.example/receipts_sheet/Receipts/A{gr_row}:F{gr_row}|Receipt GR-5022>", line)

    def test_the_documents_sit_in_their_own_block_so_the_action_never_folds(self):
        self.agent.command("last week")
        c = next(c for c in self.agent.cards.values() if c.result.invoice_number == "TH-4422")
        blocks = self.slack.messages[c.ts].blocks
        self.assertTrue(blocks[2]["text"]["text"].startswith("Suggested action: "))   # its own block
        self.assertTrue(blocks[3]["elements"][0]["text"].startswith("Documents: "))
        for b in blocks[:3]:   # each block short enough that Slack never folds it
            self.assertLessEqual(len(b["text"]["text"].split("\n")), 4)
            self.assertLess(len(b["text"]["text"]), 400)

    def test_the_fake_invoice_card_shows_both_flags_and_the_action_unfolded(self):
        self.agent.command("last week")
        c = next(c for c in self.agent.cards.values() if c.result.invoice_number == "FP-5541")
        blocks = self.slack.messages[c.ts].blocks
        self.assertIn("Invoice asks for payment to account ****7302. On record: ****1946.", blocks[1]["text"]["text"])
        self.assertTrue(blocks[2]["text"]["text"].startswith("Suggested action: Call the vendor"))
        self.assertNotIn("Open invoice", blocks[0]["text"]["text"])

    def test_slack_does_not_unfurl_the_links(self):
        self.agent.command("last week")
        self.assertEqual(self.slack.kw, {"unfurl_links": False, "unfurl_media": False})

    def test_no_po_on_the_invoice_links_the_likely_po(self):
        self.agent.command("last week")
        line = self.docs_line(self.card_text("FP-5534"))
        [po_row] = self.rows("POs", 0, "PO-10410")
        self.assertIn(f"/POs/A{po_row}:L{po_row}|Likely PO PO-10410>", line)
        self.assertIn("|Receipt GR-5021>", line)

    def test_no_receipt_says_so(self):
        self.agent.command("before last week")
        self.assertTrue(self.docs_line(self.card_text("LE-0931")).endswith(" · No goods receipt yet"))

    def test_two_receipts_on_one_po_open_together(self):
        self.agent.command("before last week")
        [(ts, _)] = list(self.agent.ready_msgs.items())
        row = next(b["text"]["text"] for b in self.slack.messages[ts].blocks[1:]
                   if b.get("text") and "MB-7720" in b["text"]["text"])
        got = self.rows("Receipts", 1, "PO-10409")
        self.assertIn(f"/Receipts/A{min(got)}:F{max(got)}|Receipts GR-5019, GR-5020>", row)

    def test_every_ready_row_has_the_three_documents_and_keeps_them_once_decided(self):
        self.agent.command("last week")
        [(ts, state)] = list(self.agent.ready_msgs.items())
        rows = [b["text"]["text"] for b in self.slack.messages[ts].blocks[1:] if b.get("block_id", "").startswith("line_")]
        self.assertEqual(len(rows), len(state.results))
        for row in rows:
            self.assertRegex(row, r"\|Invoice> · <[^|]+\|PO-\d+> · <[^|]+\|Receipts? GR-")
        approve_each(self.agent, ts, MAYA)
        self.assertIn("|Invoice>", self.slack.messages[ts].blocks[1]["text"]["text"])

    def test_if_the_links_cannot_be_made_the_card_still_posts_with_the_invoice_link(self):
        self.store.document_records = lambda results: {}
        self.agent.command("last week")
        text = self.card_text("TH-4422")
        self.assertNotIn("Documents:", text)
        self.assertIn("|Open invoice>", text.split("\n")[0])


class StepLinks(OnGoogle):
    """After a click, the card or row links to where the step landed (agreed 2026-12-12)."""

    def outcome(self, ts):
        return self.slack.messages[ts].blocks[-1]["elements"][0]["text"]

    def test_a_posted_invoice_links_its_row_on_entries(self):
        self.agent.command("last week")
        [(ts, state)] = list(self.agent.ready_msgs.items())
        r = state.results[0]
        self.agent.post_click(ts, r.message_id, "approve", MAYA)
        text = str(self.slack.messages[ts].blocks)
        m = __import__("re").search(r"https://sheets.example/bc_sheet/Entries/A(\d+):N\1\|Entries row>", text)
        self.assertIsNotNone(m, text)
        row = self.g.tabs["bc_sheet"]["Entries"][int(m.group(1)) - 1]
        self.assertEqual((row[1], row[6]), (r.invoice_number, "posted"))

    def test_agree_on_a_flag_links_the_audit_log(self):
        self.agent.command("last week")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "FP-5541")
        self.agent.card_click(key, "approve", MAYA)
        self.assertTrue(self.outcome(self.agent.cards[key].ts).endswith(
            "Nothing was sent · <https://sheets.example/audit_sheet/Log|Audit log>"))

    def test_not_a_problem_links_the_corrections_row_and_the_thread_says_so_too(self):
        self.agent.command("last week")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "FP-5541")
        self.agent.card_click(key, "reject", MAYA)
        self.assertEqual(self.outcome(self.agent.cards[key].ts),
                         "Not a problem, says Maya · "
                         "<https://sheets.example/bc_sheet/Corrections/A2:K2|Corrections row> · "
                         "<https://sheets.example/audit_sheet/Log|Audit log>")
        self.assertEqual(self.g.tabs["bc_sheet"]["Corrections"][1][1], "FP-5541")
        logged = next(p.text for p in self.slack.posts if "No rule has changed" in p.text)
        self.assertTrue(logged.endswith("|Corrections row>"))

    def test_a_proposed_rule_change_links_the_settings_doc(self):
        self.agent.command("")
        for n in ("TH-4422", "TH-4430"):
            key = next(k for k, c in self.agent.cards.items()
                       if c.result.invoice_number == n and c.finding.code == "PRICE_ABOVE")
            self.agent.card_click(key, "reject", MAYA)
        proposal = next(p.text for p in self.slack.posts if p.text.startswith("Rule change to approve"))
        self.assertTrue(proposal.endswith(" · <https://docs.example/settings_doc|Settings Doc>"))

    def test_a_sent_note_links_the_note_and_a_vendor_email_links_the_email(self):
        self.agent.command("last week")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4422")
        self.agent.card_click(key, "approve", MAYA)
        [note] = [p for p in self.slack.posts if p.channel == "C_procurement"]
        self.assertIn(f"<https://slack.example/archives/C_procurement/p{note.ts.replace('.', '')}|See the note> · "
                      "<https://sheets.example/audit_sheet/Log|Audit log>", self.outcome(self.agent.cards[key].ts))
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "LE-0944")
        self.agent.card_click(key, "approve", MAYA)
        out = self.outcome(self.agent.cards[key].ts)
        self.assertIn("https://mail.google.com/mail/u/?authuser=ap.agent.demo@example.com#search/", out)
        self.assertIn("|See the email> · <https://sheets.example/audit_sheet/Log|Audit log>", out)

    def test_the_run_summary_links_the_audit_log(self):
        self.agent.command("last week")
        self.assertIn("Every action and decision goes in the <https://sheets.example/audit_sheet/Log|audit log>.",
                      self.slack.posts[0].text)


class Escaping(unittest.TestCase):
    def test_links_stay_clickable_and_other_text_is_escaped(self):
        from apagent.slack_blocks import esc_links
        self.assertEqual(esc_links("a < b & c · <https://x.example/p?a=1&b=2|See it>"),
                         "a &lt; b &amp; c · <https://x.example/p?a=1&b=2|See it>")


class LocalFiles(unittest.TestCase):
    def test_no_documents_line_without_the_google_files(self):
        from tests.test_slack import Base
        b = Base("run")
        b.setUp()
        self.addCleanup(b.tearDown)
        b.agent.command("last week")
        self.assertTrue(all("Documents:" not in b.slack.messages[c.ts].text for c in b.agent.cards.values()))


class GoogleLink(unittest.TestCase):
    def test_a_range_link_opens_the_tab_with_the_rows_selected(self):
        from tests.test_google_calls import bare_google
        g = bare_google({"bc_sheet": "BC"})
        g.sheets.spreadsheets.return_value.get.return_value.execute.return_value = {
            "sheets": [{"properties": {"title": "POs", "sheetId": 77}}]}
        self.assertEqual(g.range_link("bc_sheet", "POs", 5, 6, "L"),
                         "https://docs.google.com/spreadsheets/d/BC/edit#gid=77&range=A5:L6")
        g.range_link("bc_sheet", "POs", 7, 7, "L")
        self.assertEqual(g.sheets.spreadsheets.return_value.get.call_count, 1)   # asked once


if __name__ == "__main__":
    unittest.main()
