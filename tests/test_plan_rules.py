"""What changed with the launch plan: the check name, the approver, the quiet channel alert and the
bank details check.

    python3 -m unittest tests.test_plan_rules
"""
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import channels, settings as settings_mod  # noqa: E402
from apagent.match import CHECKS, Matcher  # noqa: E402
from apagent.store import LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_slack import MAYA, Base  # noqa: E402


class CheckTable(unittest.TestCase):
    def test_check_names_match_the_appendix_word_for_word(self):
        """Launch plan check table: all six rows."""
        self.assertEqual(list(CHECKS.values()), [
            "Duplicate or unknown sender", "Invoice usable", "PO and receipt usable and match",
            "Vendor and item (invoice vs PO)", "Price and currency (invoice vs PO)",
            "Quantity (invoice vs PO and receipt)"])

    def test_row_one_flags_the_invoice_for_the_ap_team(self):
        from apagent.match import ACTION_DUPLICATE
        self.assertEqual(ACTION_DUPLICATE, "Flag the invoice")
        self.assertEqual(settings_mod.load().owners["VENDOR_UNKNOWN"], "ap_team")


class Approver(unittest.TestCase):
    """Launch plan check table: "Who approves a matched invoice, and does the amount change that? Assumed: AP team can
    approve all". The setting stays, since the amount question is open for Halbrook."""

    def test_the_settings_say_no_limit(self):
        self.assertEqual(json.loads(settings_mod.DEFAULT_PATH.read_text())["rules"]["approval_limit_usd"], "No limit")
        self.assertIsNone(settings_mod.load().rules.approval_limit_usd)

    def test_no_limit_reads_in_any_of_the_ways_a_person_might_type_it(self):
        for raw in ("No limit", "no limit.", "None", "No limit, AP team approves all"):
            self.assertTrue(settings_mod.is_no_limit(raw), raw)
        self.assertFalse(settings_mod.is_no_limit("10,000"))

    def test_with_no_limit_the_ap_team_approves_every_invoice(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = LocalStore(folder=tmp.name)
        store.reset()
        _, _, results, _ = run_mod.run(store, "2026-12-11")
        self.assertEqual({r.approver for r in results}, {"ap_team"})
        self.assertEqual(next(r for r in results if r.invoice_number == "MB-7735").total, Decimal("12480.00"))

    def test_a_limit_typed_in_the_doc_still_routes_above_it_to_the_ap_lead(self):
        d = json.loads(settings_mod.DEFAULT_PATH.read_text())
        d["rules"]["approval_limit_usd"] = "10,000"
        s = settings_mod.parse(d)
        store = LocalStore(folder=tempfile.mkdtemp())
        data = store.load("2026-12-11")
        results = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], "2026-12-11").match_all(
            data["invoices"])
        self.assertEqual(next(r for r in results if r.invoice_number == "MB-7735").approver, "ap_lead")

    def test_the_settings_doc_shows_no_limit(self):
        from apagent import settings_doc
        html = settings_doc.to_html(json.loads(settings_mod.DEFAULT_PATH.read_text()))
        self.assertIn("No limit", html)


class QuietChannel(unittest.TestCase):
    """Launch plan, "Invoice missed": alerts the AP team when a channel sends no invoices for a day."""

    def inv(self, day):
        return {"email": {"received_at": f"{day}T09:00:00-08:00"}}

    def test_the_day_checked_is_the_last_working_day_before_the_run(self):
        self.assertEqual(str(channels.last_working_day("2026-12-16")), "2026-12-15")   # Wed -> Tue
        self.assertEqual(str(channels.last_working_day("2026-12-14")), "2026-12-11")   # Mon -> Fri

    def test_a_channel_with_no_invoice_that_day_gets_an_alert(self):
        self.assertEqual(channels.quiet([self.inv("2026-12-14")], "2026-12-16"), [{"channel": "Gmail", "day": "2026-12-15"}])
        self.assertEqual(channels.quiet([self.inv("2026-12-15")], "2026-12-16"), [])

    def test_the_alert_text_follows_the_copy_rules(self):
        from apagent import rails
        text = channels.alert_text({"channel": "Gmail", "day": "2026-12-15"}, "<@U1>")
        self.assertTrue(text.startswith("<@U1> Channel alert: no invoices came in by Gmail on Tue, Dec 15."))
        self.assertEqual(rails.copy_problems(text), [])


class QuietChannelInARun(Base):
    def test_dec_11_has_no_alert_and_dec_16_alerts_for_dec_15(self):
        _, data, _, _ = run_mod.run(self.store, "2026-12-11")
        self.assertEqual(data["quiet_channels"], [])
        _, data, _, _ = run_mod.run(self.store, "2026-12-16")
        self.assertEqual(data["quiet_channels"], [{"channel": "Gmail", "day": "2026-12-15"}])
        self.assertEqual(self.store.load_runs()[-1]["quiet_channels"], data["quiet_channels"])
        [row] = [r for r in self.store.load_audit() if r["Action"] == "Channel alert"]
        self.assertIn("no invoices came in by Gmail on Tue, Dec 15", row["Details"])

    def test_slack_puts_the_alert_in_the_run_summary_and_tags_the_ap_team(self):
        self.start("as of Dec 16")
        lines = self.slack.posts[0].text.split("\n")
        self.assertIn(f"<@{MAYA}> Channel alert: no invoices came in by Gmail on Tue, Dec 15.", lines[1])
        self.assertIn("Channel alert", self.agent.last_summary)

    def test_no_alert_line_on_dec_11(self):
        self.start()
        self.assertNotIn("Channel alert", self.slack.posts[0].text)


class BankDetails(unittest.TestCase):
    """Launch plan: phishing signals include changed bank details. Assumed: vendor records hold bank details."""

    def test_the_seed_email_asking_for_a_new_account_is_held_for_the_ap_team(self):
        from tests.test_match_edges import one, seed_invoice
        r = one(seed_invoice("FP-5541"))
        f = next(x for x in r.mismatches if x.code == "BANK_DETAILS_CHANGED")
        self.assertEqual(f.what, "Bank details differ from the vendor record for Fernhollow Packaging")
        self.assertEqual(f.why, "Invoice asks for payment to account ****7302. On record: ****1946.")
        self.assertEqual(f.action, "Call the vendor on the number on record before any reply")
        self.assertEqual((f.check_name, f.owner, f.draft_note), ("Duplicate or unknown sender", "ap_team", False))

    def test_the_account_on_record_passes_in_any_format(self):
        from tests.test_match_edges import one, seed_invoice
        inv = seed_invoice("FP-5520")   # Fernhollow, matched
        for printed in ("****1946", "account ending 1946", "XXXX-1946"):
            inv["bank_account"] = printed
            self.assertNotIn("BANK_DETAILS_CHANGED", one(inv).codes, printed)

    def test_the_card_shows_the_account_ending_however_claude_copied_it(self):
        from tests.test_match_edges import one, seed_invoice
        inv = seed_invoice("FP-5541")
        inv["bank_account"] = "Dummy Bank, account ****7302"
        f = next(x for x in one(inv).mismatches if x.code == "BANK_DETAILS_CHANGED")
        self.assertEqual(f.why, "Invoice asks for payment to account ****7302. On record: ****1946.")

    def test_an_invoice_that_prints_no_account_is_not_flagged(self):
        from tests.test_match_edges import one, seed_invoice
        inv = seed_invoice("FP-5520")
        inv["bank_account"] = None
        self.assertEqual(one(inv).posting, "ready_to_post")

    def test_a_vendor_with_no_account_on_record_is_held(self):
        from apagent import data_io
        from tests.test_match_edges import one, seed_invoice
        data = data_io.load_seed()
        for v in data["vendors"]:
            if v["vendor_id"] == "V104":
                v["bank_account"] = ""
        r = one(seed_invoice("FP-5520"), data=data)
        self.assertEqual(r.codes, {"BANK_DETAILS_CHANGED"})
        self.assertIn("On record: none.", r.mismatches[0].why)

    def test_every_vendor_has_an_account_and_every_other_invoice_pays_it(self):
        from apagent import data_io
        d = data_io.load_seed()
        bank = {v["name"]: v["bank_account"] for v in d["vendors"]}
        self.assertTrue(all(bank.values()))
        odd = [i["invoice_number"] for i in d["invoices"] if i["bank_account"] != bank[i["vendor_name"]]]
        self.assertEqual(odd, ["FP-5541"])

    def test_the_pdf_prints_it_and_claude_is_asked_for_it(self):
        from apagent import pdf, reader
        from tests.test_reader import seed_pdf
        _, b = seed_pdf("FP-5541")
        self.assertIn(b"Pay to account:", b)
        self.assertIn(b"account ****7302", b)
        self.assertIn("bank_account", reader.SCHEMA["required"])
        self.assertEqual(reader.PROMPT_VERSION, "2")   # every PDF is read again once, with the new field
        inv = reader.to_invoice({"bank_account": " ****7302 "}, {}, "m")
        self.assertEqual(inv["bank_account"], "****7302")

    def test_the_vendors_tab_has_a_bank_account_column(self):
        from apagent import layout
        self.assertIn(("bank_account", "Bank account", "text"), layout.VENDORS)

    def test_it_is_a_mismatch_type_owned_by_the_ap_team(self):
        self.assertIn(("bank_details_changed", "Bank details changed", ["BANK_DETAILS_CHANGED"]),
                      settings_mod.MISMATCH_TYPES)
        self.assertEqual(settings_mod.load().owners["BANK_DETAILS_CHANGED"], "ap_team")

    def test_the_answer_key_expects_both_phishing_signals_on_fp_5541(self):
        from apagent import runlog
        key = runlog.load_key()[("FP-5541", "2026-12-11")]
        self.assertEqual(sorted(key["flag"]), ["bank_details_changed", "sender_not_on_record"])


class BankDetailsInSlack(Base):
    def test_its_card_has_no_draft_and_approve_emails_no_one(self):
        from tests.test_slack import buttons
        self.start()
        [key] = [k for k, c in self.agent.cards.items() if c.result.invoice_number == "FP-5541"]   # one card
        card = self.slack.messages[self.agent.cards[key].ts]
        self.assertEqual([b["text"]["text"] for b in buttons(card)], ["Agree, flag it", "Not a problem"])
        self.assertIn('Lookalike sender, one letter off the address on record (an "l" is missing)', card.text)
        self.assertIn("Bank details differ from the vendor record", card.text)
        self.assertIn("Invoice asks for payment to account ****7302. On record: ****1946.", card.text)
        self.agent.card_click(key, "approve", MAYA)
        self.assertEqual(self.slack.in_channel("procurement"), [])

    def test_a_new_invoice_made_on_request_pays_the_account_on_record(self):
        self.agent.command("new invoice lumenford qty 200")
        added = self.store.load("2026-12-11")["invoices"][-1]
        self.assertEqual(added["bank_account"], "****6038")


class ResetAfterAnUpgrade(unittest.TestCase):
    """A reset after the agent gains a mismatch type keeps the real Slack IDs and replaces out-of-date PDFs."""

    def doc_without_the_bank_row(self, g, ids):
        from apagent import settings_doc
        data = json.loads(settings_mod.DEFAULT_PATH.read_text())
        for role, uid in ids.items():
            data["contacts"][role]["slack_user"] = uid
        html = settings_doc.to_html(data)
        start = html.index("<tr><td>Bank details changed</td>")
        g.write_doc_html("settings_doc", html[:start] + html[html.index("</tr>", start) + 5:])

    def test_the_slack_ids_survive_a_doc_missing_a_newer_row(self):
        from apagent.store import GoogleStore
        from tests.test_step2 import FakeGoogle
        g = FakeGoogle()
        ids = {"ap_team": "U0REALMAYA", "ap_lead": "U0REALMAYA", "warehouse": "U0REALLUIS"}
        self.doc_without_the_bank_row(g, ids)
        store = GoogleStore(google=g)
        with self.assertRaises(settings_mod.SettingsError):
            store.load_settings()   # the old Doc really is missing the row
        store.reset()
        s = store.load_settings()
        self.assertEqual({r: s.contacts[r]["slack_user"] for r in ids}, ids)
        self.assertEqual(s.owners["BANK_DETAILS_CHANGED"], "ap_team")

    def test_an_unreadable_owners_table_stops_the_reset_before_it_changes_anything(self):
        from apagent.store import GoogleStore
        from tests.test_step2 import FakeGoogle
        g = FakeGoogle()
        g.write_doc_html("settings_doc", "<html><body><table><tr><td>nothing</td></tr></table></body></html>")
        g.tabs["bc_sheet"]["Entries"] = [["kept"]]
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            GoogleStore(google=g).reset()
        self.assertIn("Reset stopped before changing anything", str(ctx.exception))
        self.assertEqual(g.tabs["bc_sheet"]["Entries"], [["kept"]])

    def test_a_seed_email_with_an_old_pdf_is_replaced_and_other_mail_is_left_alone(self):
        import copy
        from apagent import data_io, inbox, pdf, vendor_email
        from tests.test_inbox import FakeGmail
        g = FakeGmail()
        d = data_io.load_seed()
        vendors = {v["name"]: v for v in d["vendors"]}
        old = copy.deepcopy(d["invoices"])
        for i in old:
            i.pop("bank_account")   # the PDFs placed before the bank details change
        inbox.ensure_seeded(g, old, d["vendors"])
        import base64
        other = g.msgs["g1"].replace(b"ap-agent-seed.example", b"someone-else.example")
        g.insert_email(base64.urlsafe_b64encode(other))  # not a demo email
        trashed, placed = inbox.reset(g, d["invoices"], d["vendors"])
        self.assertEqual((trashed, placed), (20, 20))
        fetched = {mid: b for b, _, mid in inbox.fetch(g, "2026-12-11")}
        fp = next(i for i in d["invoices"] if i["invoice_number"] == "FP-5541")
        self.assertEqual(fetched[fp["message_id"]], pdf.render(fp, vendors["Fernhollow Packaging"]))
        self.assertTrue(any(m.startswith("gmail-") for m in fetched))
        self.assertEqual(inbox.reset(g, d["invoices"], d["vendors"]), (0, 0))   # up to date: nothing changes


class RunLocal(unittest.TestCase):
    """run_local.py prints the match in the terminal with no keys. It crashed on "No limit" before 2026-12-12."""

    def test_it_runs_on_dec_11_and_dec_16(self):
        import contextlib
        import io
        import run_local
        for argv in ([], ["--as-of", "2026-12-16"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_local.main(argv), 0, argv)
            self.assertIn("AP team approves all", out.getvalue())


if __name__ == "__main__":
    unittest.main()
