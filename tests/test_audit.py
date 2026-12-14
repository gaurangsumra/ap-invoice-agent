"""The audit log: a row for every action the agent takes and every decision a person makes, only ever added to.

    python3 -m unittest tests.test_audit
"""
import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import audit, settings as settings_mod  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_slack import approve_each, MAYA, Base  # noqa: E402
from tests.test_step2 import FakeGoogle  # noqa: E402


class ARun(Base):
    def rows(self):
        return self.store.load_audit()

    def test_a_run_writes_its_own_row_then_one_per_invoice_with_one_run_id(self):
        run_mod.run(self.store, "2026-12-11")
        rows = self.rows()
        self.assertEqual(list(rows[0].keys()), audit.HEADER)
        self.assertEqual(rows[0]["Action"], "Run finished")
        self.assertIn("20 received, 20 logged, 10 matched, 10 need action.", rows[0]["Details"])
        self.assertIn("Answer key: 0 missed, 0 false alarms.", rows[0]["Details"])
        self.assertEqual([r["Action"] for r in rows[1:]], ["Checked invoice"] * 20)
        self.assertEqual(len({r["Run"] for r in rows}), 1)
        self.assertTrue(all(r["Who"] == "AP Agent" for r in rows))

    def test_each_invoice_row_says_what_was_found_and_why(self):
        run_mod.run(self.store, "2026-12-11")
        fp = next(r for r in self.rows() if r["Invoice"] == "FP-5541")
        self.assertEqual((fp["Vendor"], fp["Result"]), ("Fernhollow Packaging", "Held, mismatch"))
        self.assertIn("Flagged: Sender not on record, Bank details changed.", fp["Details"])
        self.assertIn("Invoice asks for payment to account ****7302. On record: ****1946.", fp["Details"])
        self.assertIn("billing@fernholow-packaging.example", fp["Details"])
        ready = [r for r in self.rows() if r["Result"] == "Ready to post"]
        self.assertEqual(len(ready), 10)
        self.assertTrue(all("All three documents agree." in r["Details"] for r in ready))

    def test_a_stopped_run_is_logged_with_its_error(self):
        class Broken(LocalStore):
            def load_settings(self):
                raise settings_mod.SettingsError("no Approval limit row")
        store = Broken(folder=self.tmp.name)
        with self.assertRaises(settings_mod.SettingsError):
            run_mod.run(store, "2026-12-11")
        [row] = store.load_audit()
        self.assertEqual((row["Action"], row["Result"]), ("Run stopped", "Stopped"))
        self.assertIn("no Approval limit row", row["Details"])

    def test_the_log_is_only_added_to_and_a_reset_does_not_clear_it(self):
        run_mod.run(self.store, "2026-12-11")
        before = self.rows()
        self.agent.command("reset", MAYA)
        after = self.rows()
        self.assertEqual(after[:len(before)], before)
        self.assertEqual((after[-1]["Action"], after[-1]["Who"], after[-1]["Slack ID"]),
                         ("Reset the starting data", "Maya", MAYA))

    def test_writing_the_log_never_stops_a_run(self):
        class NoLog(LocalStore):
            def append_audit(self, rows):
                raise OSError("disk full")
        err = io.StringIO()
        with redirect_stderr(err):
            s, data, results, counts = run_mod.run(NoLog(folder=self.tmp.name), "2026-12-11")
        self.assertEqual(len(results), 20)
        self.assertIn("Audit log not written", err.getvalue())

    def test_a_cell_that_looks_like_a_formula_stays_text_in_the_csv(self):
        self.store.append_audit([audit.row("Checked invoice", invoice="=HYPERLINK(1)", details="-5 units")])
        row = self.rows()[-1]
        self.assertEqual((row["Invoice"], row["Details"]), ("'=HYPERLINK(1)", "'-5 units"))


class PeopleInSlack(Base):
    def rows(self, action):
        return [r for r in self.store.load_audit() if r["Action"] == action]

    def test_who_asked_for_the_run_is_logged(self):
        self.agent.command("", MAYA)
        [row] = self.rows("Asked for a run")
        self.assertEqual((row["Who"], row["Slack ID"]), ("Maya", MAYA))

    def test_an_approve_logs_who_what_the_agent_did_and_the_words_it_sent(self):
        self.start()
        card = self.card_for("TH-4422")
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        [row] = self.rows("Sent the note")
        self.assertEqual((row["Who"], row["Slack ID"], row["Invoice"]), ("Maya", MAYA, "TH-4422"))
        self.assertEqual(row["Run"], card.run)
        self.assertIn("Note sent: TH-4422 to Luis, Procurement in #procurement.", row["Details"])
        self.assertIn("Words sent: Hi Luis, could you please help with invoice TH-4422", row["Details"])

    def test_a_reject_logs_the_decision_and_the_correction(self):
        self.start()
        self.agent.card_click(self.key_for("QF-2311"), "reject", MAYA)
        [row] = self.rows("Marked not a problem")
        self.assertEqual(row["Invoice"], "QF-2311")
        [corr] = self.rows("Logged a correction")
        self.assertEqual(corr["Who"], "AP Agent")
        self.assertIn("Rejected by Maya. Maya didn't take the suggested action on QF-2311 and gave no reason",
                      corr["Details"])

    def test_an_edit_is_logged_with_before_and_after_and_the_send_says_it_was_edited(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.save_draft(key, "Hi Luis, please call Tindlewood about the price. Thanks, Maya", MAYA)
        [edit] = self.rows("Edited the draft note")
        self.assertEqual(edit["Who"], "Maya")
        self.assertIn("Before: Hi Luis", edit["Details"])
        self.assertIn("After: Hi Luis, please call Tindlewood", edit["Details"])
        self.agent.card_click(key, "approve", MAYA)
        [row] = self.rows("Sent the note")
        self.assertIn("Words sent, edited by a person: Hi Luis, please call Tindlewood", row["Details"])

    def test_ready_to_post_clicks_and_a_refusal_are_logged(self):
        self.start()
        ts, state = self.ready_msg()
        other = next(r.invoice_number for r in state.results if r.invoice_number != "QF-2291")
        self.agent.post_click(ts, self.mid("QF-2291"), "approve", "U0STRANGER")
        [refused] = self.rows("Approval refused")
        self.assertEqual((refused["Slack ID"], refused["Invoice"]), ("U0STRANGER", "QF-2291"))
        self.assertIn("Only Maya, AP team can approve QF-2291", refused["Details"])
        self.agent.post_click(ts, self.mid("QF-2291"), "approve", MAYA)
        self.agent.post_click(ts, self.mid(other), "reject", MAYA)
        [posted] = self.rows("Approved and posted")
        self.assertEqual(posted["Invoice"], "QF-2291")
        self.assertIn("Posted to Entries, approved by Maya.", posted["Details"])
        self.assertEqual([r["Invoice"] for r in self.rows("Rejected, not posted")], [other])


class InvoiceStatus(Base):
    def status(self, number):
        return next(r for r in self.store.load_status() if r["Invoice"] == number)

    def test_after_a_run_each_invoice_has_one_row_with_what_it_needs(self):
        run_mod.run(self.store, "2026-12-11")
        rows = self.store.load_status()
        self.assertEqual(list(rows[0].keys()), audit.STATUS_HEADER)
        self.assertEqual(len(rows), 20)
        self.assertEqual(self.status("FP-5541")["Status"], "Needs a decision")
        self.assertEqual(sum(r["Status"] == "Waiting for approval" for r in rows), 10)
        self.assertEqual(sum(r["Status"] == "Waiting for receipt" for r in rows), 0)
        self.assertEqual(sum(r["Status"] == "Needs a decision" for r in rows), 10)
        self.assertTrue(all(r["Last decision"] == "" for r in rows))

    def test_a_decision_shows_who_when_and_what_happened(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        row = self.status("TH-4422")
        self.assertEqual((row["Status"], row["Last decision"], row["By"], row["Slack ID"]),
                         ("Note sent", "Sent the note", "Maya", MAYA))
        self.assertTrue(row["When"])
        self.assertIn("Note sent: TH-4422 to Luis", row["What happened"])

    def test_a_refusal_keeps_it_open_and_the_right_approver_closes_it(self):
        self.start()
        ts, _ = self.ready_msg()
        self.agent.post_click(ts, self.mid("QF-2291"), "approve", "U0STRANGER")
        self.assertEqual(self.status("QF-2291")["Status"], "Approval refused, still open")
        self.agent.post_click(ts, self.mid("QF-2291"), "approve", MAYA)
        self.assertEqual((self.status("QF-2291")["Status"], self.status("QF-2291")["By"]), ("Posted", "Maya"))

    def test_a_rerun_keeps_the_decision_and_updates_the_check(self):
        self.start()
        self.agent.card_click(self.key_for("QF-2311"), "reject", MAYA)
        first = self.status("QF-2311")["Last checked"]
        self.agent.forget()
        self.start()
        row = self.status("QF-2311")
        self.assertEqual(row["Status"], "Marked not a problem")
        self.assertGreaterEqual(row["Last checked"], first)
        self.assertEqual(len(self.store.load_status()), 20)

    def test_a_reset_starts_the_status_over_but_the_log_keeps_everything(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        logged = len(self.store.load_audit())
        self.agent.command("reset", MAYA)
        self.assertEqual(self.store.load_status(), [])
        self.assertEqual(len(self.store.load_audit()), logged + 1)
        self.start()
        self.assertEqual(self.status("TH-4422")["Status"], "Needs a decision")

    def test_each_approval_is_one_write_and_marks_its_row_posted(self):
        self.start()
        ts, _ = self.ready_msg()
        writes = []
        real = self.store.append_audit
        self.store.append_audit = lambda rows: (writes.append(len(rows)), real(rows))
        approve_each(self.agent, ts, MAYA)
        self.assertEqual(writes, [1] * 10)
        self.assertEqual(sum(r["Status"] == "Posted" for r in self.store.load_status()), 10)


class OnGoogle(unittest.TestCase):
    def test_the_status_tab_is_rebuilt_and_the_log_is_only_added_to(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        run_mod.run(store, "2026-12-11")
        log = list(g.tabs["audit_sheet"]["Log"])
        status = g.tabs["audit_sheet"]["Invoice status"]
        self.assertEqual(status[0], audit.STATUS_HEADER)
        self.assertEqual(len(status), 21)
        run_mod.run(store, "2026-12-11")
        self.assertEqual(g.tabs["audit_sheet"]["Log"][:21], log)
        self.assertEqual(len(g.tabs["audit_sheet"]["Invoice status"]), 21)

    def test_rows_go_to_the_audit_sheet_and_a_reset_leaves_them(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        run_mod.run(store, "2026-12-11")
        log = g.tabs["audit_sheet"]["Log"]
        self.assertEqual(len(log), 21)
        self.assertEqual(log[0][3], "Run finished")
        store.reset()
        self.assertEqual(len(g.tabs["audit_sheet"]["Log"]), 21)


if __name__ == "__main__":
    unittest.main()
