"""Who owns each mismatch comes from the Settings Doc's "Mismatch | Owner" table, so a reviewer can say
"send price mismatches to Dana instead" and it is one cell edit and a rerun."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, decisions, rails, settings as settings_mod, settings_doc  # noqa: E402
from apagent.cards import card_lines  # noqa: E402
from apagent.match import Matcher  # noqa: E402

MAYA = {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}


def file_data():
    return json.loads(settings_mod.DEFAULT_PATH.read_text())


def run(s, as_of="2026-12-11"):
    d = data_io.load_seed(as_of=as_of)
    return {r.invoice_number: r for r in
            Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], as_of).match_all(d["invoices"])}


def with_owner(key, role):
    data = file_data()
    data["owners"][key] = role
    return settings_mod.parse(data)


class Coverage(unittest.TestCase):
    def test_every_mismatch_the_agent_can_raise_has_a_row(self):
        src = (ROOT / "apagent" / "match.py").read_text()
        raised = {m.group(1) for m in re.finditer(r'Finding\(\s*"([A-Z_]+)",\s*\d(.*?)\)\)', src, re.S)
                  if "mismatch=False" not in m.group(2)}
        covered = {c for _, _, codes in settings_mod.MISMATCH_TYPES for c in codes}
        self.assertEqual(raised - covered, set())

    def test_default_table_keeps_slide_3_owners(self):
        s = settings_mod.load()
        self.assertEqual((s.owners["PRICE_ABOVE"], s.owners["UNREADABLE"], s.owners["NO_RECEIPT"],
                          s.owners["DUPLICATE"]), ("procurement", "vendor", "warehouse", "ap_team"))

    def test_row_labels_follow_the_copy_rules(self):
        rails.check_copy([label for _, label, _ in settings_mod.MISMATCH_TYPES])


class LiveChange(unittest.TestCase):
    def test_price_mismatches_to_the_warehouse_changes_card_and_channel(self):
        s = with_owner("price_above", "warehouse")
        r = run(s)["TH-4422"]
        self.assertEqual(r.mismatches[0].owner, "warehouse")
        self.assertTrue(card_lines(r.mismatches[0], r, s)[-1].endswith("Owner: Dana, Warehouse"))
        results = list(run(s).values())
        rows = decisions.rows_for(results, s)
        mid = next(x.message_id for x in results if x.invoice_number == "TH-4422")
        effects, _ = decisions.apply(rows, {mid: MAYA}, results, s)
        self.assertEqual((effects[0].channel, effects[0].text), ("#warehouse", "Sent to Dana in #warehouse"))

    def test_an_unreadable_invoice_given_to_procurement_goes_to_slack_not_email(self):
        s = with_owner("unreadable", "procurement")
        results = list(run(s).values())
        mid = next(x.message_id for x in results if x.invoice_number == "LE-0944")
        effects, _ = decisions.apply(decisions.rows_for(results, s), {mid: MAYA}, results, s,
                                     inbox="ap.agent.demo@example.com")
        self.assertEqual((effects[0].channel, effects[0].email), ("#procurement", None))

    def test_changing_one_owner_changes_nothing_else(self):
        base = {n: (r.posting, r.codes, [f.owner for f in r.mismatches]) for n, r in run(settings_mod.load()).items()}
        moved = {n: (r.posting, r.codes, [f.owner for f in r.mismatches])
                 for n, r in run(with_owner("price_above", "warehouse")).items()}
        changed = {n for n in base if base[n] != moved[n]}
        self.assertEqual(changed, {"TH-4422", "TH-4430"})  # the two invoices with a price above the PO
        self.assertTrue(all(base[n][:2] == moved[n][:2] for n in base))  # results themselves do not move

    def test_waiting_and_flagged_receipts_follow_the_same_row(self):
        s = with_owner("short_receipt", "warehouse")
        self.assertEqual(run(s)["BS-1195"].mismatches[0].owner, "warehouse")
        self.assertEqual(run(s, "2026-12-16")["BS-1195"].mismatches[0].owner, "warehouse")


class InTheDoc(unittest.TestCase):
    def tables(self):
        return settings_doc.tables_for(file_data())

    def set_owner(self, tables, label, word):
        for row in tables[4]:
            if row[0] == label:
                row[1] = word
        return tables

    def test_the_doc_has_the_table_and_reads_back_the_same(self):
        t = self.tables()
        self.assertEqual(t[4][0], ["Mismatch", "Owner"])
        self.assertEqual(len(t[4]), 1 + len(settings_mod.MISMATCH_TYPES))
        self.assertEqual(settings_doc.parse_tables(t).owners, settings_mod.load().owners)
        self.assertIn("Who owns each mismatch", settings_doc.to_html(file_data()))

    def test_a_contact_name_or_a_role_in_any_case_both_work(self):
        for word in ("Dana", "dana", "Warehouse", " WAREHOUSE "):
            with self.subTest(word=word):
                t = self.set_owner(self.tables(), "Price above the PO", word)
                self.assertEqual(settings_doc.parse_tables(t).owners["PRICE_ABOVE"], "warehouse")

    def test_an_unknown_owner_stops_the_run_and_lists_the_choices(self):
        t = self.set_owner(self.tables(), "Price above the PO", "Bob")
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            settings_doc.parse_tables(t)
        msg = str(ctx.exception)
        self.assertIn('The owner for "Price above the PO" reads "Bob"', msg)
        self.assertIn("Procurement", msg)
        self.assertIn("Dana", msg)

    def test_a_missing_row_or_table_stops_the_run(self):
        t = self.tables()
        t[4] = [r for r in t[4] if r[0] != "Short receipt"]
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            settings_doc.parse_tables(t)
        self.assertIn('no "Short receipt" row', str(ctx.exception))
        with self.assertRaises(settings_mod.SettingsError):
            settings_doc.parse_tables(self.tables()[:4])

    def test_the_file_refuses_an_unknown_role(self):
        data = file_data()
        data["owners"]["price_above"] = "dana"
        with self.assertRaises(settings_mod.SettingsError):
            settings_mod.parse(data)

    def test_a_renamed_contact_works_by_their_new_name(self):
        data = file_data()
        data["contacts"]["warehouse"]["name"] = "Priya"
        t = self.set_owner(settings_doc.tables_for(data), "Price above the PO", "Priya")
        self.assertEqual(settings_doc.parse_tables(t).owners["PRICE_ABOVE"], "warehouse")


if __name__ == "__main__":
    unittest.main()
