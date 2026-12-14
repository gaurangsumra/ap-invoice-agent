"""Step 2: entries on record, the Sheet layouts, the Settings Doc, and both stores.

The Google store is tested against FakeGoogle, which behaves like the Sheets and Docs APIs do
(every cell comes back as text, trailing blank cells are dropped, the Doc comes back as Docs JSON).
"""
import copy
import dataclasses
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, entries as entries_mod, layout, rails, settings as settings_mod, settings_doc  # noqa: E402
from apagent.match import DUPLICATE, READY, Matcher  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402

import run as run_mod  # noqa: E402


def match(data, as_of="2026-12-11", s=None):
    s = s or settings_mod.load()
    return Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], as_of).match_all(data["invoices"])


# ---------- a stand-in for Google that behaves like the real APIs ----------
class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = ""

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr":
            self.tables[-1].append(self.row)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data


class FakeGoogle:
    def __init__(self):
        self.tabs = {"bc_sheet": {}, "receipts_sheet": {}}
        self.html = {}

    @staticmethod
    def _as_sheets_returns(rows):
        out = []
        for row in rows:
            cells = ["" if c is None else str(c) for c in row]
            while cells and cells[-1] == "":
                cells.pop()  # the Sheets API drops trailing blank cells
            out.append(cells)
        return out

    def write_tabs(self, key, tabs):
        for t, rows in tabs.items():
            self.tabs[key][t] = self._as_sheets_returns(rows)

    def read_tabs(self, key, tabs):
        return {t: copy.deepcopy(self.tabs.get(key, {}).get(t, [])) for t in tabs}

    def append_rows(self, key, tab, rows):
        self.tabs.setdefault(key, {}).setdefault(tab, []).extend(copy.deepcopy(rows))

    def tab_link(self, key, tab):
        return f"https://sheets.example/{key}/{tab.replace(' ', '_')}"

    def links(self):
        return {"AP Agent settings": "https://docs.example/settings_doc"}

    def range_link(self, key, tab, first_row, last_row, last_col):
        return f"https://sheets.example/{key}/{tab.replace(' ', '_')}/A{first_row}:{last_col}{last_row}"

    def replace_tab(self, key, tab, rows):
        self.tabs.setdefault(key, {})[tab] = self._as_sheets_returns(rows)

    def write_doc_html(self, key, html_text):
        self.html[key] = html_text

    def read_doc(self, key):
        p = _Tables()
        p.feed(self.html[key])
        content = [{"paragraph": {"elements": [{"textRun": {"content": "Heading\n"}}]}}]
        for t in p.tables:
            content.append({"table": {"tableRows": [
                {"tableCells": [{"content": [{"paragraph": {"elements": [{"textRun": {"content": c + "\n"}}]}}]}
                                for c in row]} for row in t]}})
        return {"body": {"content": content}}

    def set_rule(self, label, value):
        """Edit one Rules row, the way the AP lead would in the Doc."""
        import re
        self.html["settings_doc"] = re.sub(rf"(<td>{re.escape(label)}</td><td>)[^<]*(</td>)",
                                           rf"\g<1>{value}\g<2>", self.html["settings_doc"])


# ---------- entries ----------
class Entries(unittest.TestCase):
    def setUp(self):
        self.data = data_io.load_seed()
        self.results = match(self.data)

    def write(self, entries=None, results=None):
        return entries_mod.write_run(self.data["entries"] if entries is None else entries,
                                     results or self.results, self.data["invoices"], self.data["pos"])

    def test_one_unposted_entry_per_logged_invoice_except_the_duplicate(self):
        out, counts = self.write()
        self.assertEqual(counts, {"added": 19, "updated": 0, "kept": 0})
        self.assertEqual(len(out), 21)  # 2 on record + 19
        new = [e for e in out if e["status"] == entries_mod.UNPOSTED]
        self.assertEqual(len(new), 19)
        self.assertNotIn("msg-2026-12-10-pg3290", [e["source_message_id"] for e in new])

    def test_rerun_updates_in_place_and_changes_nothing(self):
        once, _ = self.write()
        twice, counts = self.write(once, match({**self.data, "entries": once}))
        self.assertEqual(counts, {"added": 0, "updated": 19, "kept": 0})
        self.assertEqual(once, twice)

    def test_posted_entry_is_never_overwritten(self):
        out, _ = self.write()
        by = {r.invoice_number: r for r in self.results}
        out, posted = entries_mod.post(out, by["QF-2291"], {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-14", settings_mod.load())
        self.assertTrue(posted)
        again, counts = self.write(out, match({**self.data, "entries": out}))
        e = next(x for x in again if x["invoice_number"] == "QF-2291")
        self.assertEqual((e["status"], e["posted_by"], counts["kept"]), ("posted", "Maya", 1))

    def test_posting_twice_is_harmless(self):
        out, _ = self.write()
        r = next(x for x in self.results if x.invoice_number == "QF-2291")
        out, first = entries_mod.post(out, r, {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-14", settings_mod.load())
        out2, second = entries_mod.post(out, r, {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-15", settings_mod.load())
        self.assertEqual((first, second), (True, False))
        self.assertEqual(out, out2)

    def test_posting_needs_an_entry_and_an_approval(self):
        r = next(x for x in self.results if x.invoice_number == "QF-2291")
        with self.assertRaises(rails.RailError):
            entries_mod.post([], r, {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-14", settings_mod.load())
        out, _ = self.write()
        held = next(x for x in self.results if x.invoice_number == "TH-4422")
        with self.assertRaises(rails.RailError):
            entries_mod.post(out, held, {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}, "2026-12-14", settings_mod.load())

    def test_entry_lines_count_only_against_the_vendors_own_po(self):
        out, _ = self.write()
        e = next(x for x in out if x["invoice_number"] == "PG-3315")  # cites Tindlewood's PO
        self.assertEqual(e["lines"], [])
        e = next(x for x in out if x["invoice_number"] == "FP-5534")  # PO suggested by the agent
        self.assertEqual((e["po_number"], e["po_source"][:9]), ("PO-10410", "Suggested"))

    def test_entries_read_like_the_sheet(self):
        out, _ = self.write()
        e = next(x for x in out if x["invoice_number"] == "MB-7735")  # $12,480, under the demo limit
        self.assertEqual((e["match_result"], e["approver"]), ("Ready for approval", "AP team"))
        s = settings_mod.load()
        slide3 = dataclasses.replace(s, rules=dataclasses.replace(s.rules, approval_limit_usd=Decimal("10000")))
        out, _ = self.write(results=match(self.data, s=slide3))
        e = next(x for x in out if x["invoice_number"] == "MB-7735")
        self.assertEqual(e["approver"], "AP lead")

    def test_write_refuses_an_incomplete_batch(self):
        with self.assertRaises(rails.RailError):
            self.write(results=self.results[:-1])

    def test_missing_total_is_stored_blank_and_survives_the_sheet(self):
        d = data_io.load_seed()
        inv = next(i for i in d["invoices"] if i["invoice_number"] == "QF-2291")
        inv["total"] = ""
        res = match(d)
        out, _ = entries_mod.write_run(d["entries"], res, d["invoices"], d["pos"])
        e = next(x for x in out if x["invoice_number"] == "QF-2291")
        self.assertIsNone(e["total"])
        rows = FakeGoogle._as_sheets_returns(layout.to_rows(out, layout.ENTRIES))
        layout.from_rows(rows, layout.ENTRIES, "Entries")  # must not stop the next run

    def test_duplicate_in_one_batch_enters_the_first_copy_only(self):
        d = data_io.load_seed()
        again = copy.deepcopy(next(i for i in d["invoices"] if i["invoice_number"] == "MB-7713"))
        again["message_id"] = "msg-resend"
        again["email"]["received_at"] = "2026-12-11T12:00:00-08:00"
        d["invoices"].append(again)
        out, _ = entries_mod.write_run(d["entries"], match(d), d["invoices"], d["pos"])
        mb = [x for x in out if x["invoice_number"] == "MB-7713"]
        self.assertEqual(len(mb), 1)
        self.assertEqual(mb[0]["match_result"], "Held, duplicate")


class NextDayShort(unittest.TestCase):
    def test_billing_the_same_quantity_again_is_caught(self):
        data = data_io.load_seed()
        out, _ = entries_mod.write_run(data["entries"], match(data), data["invoices"], data["pos"])
        later = {**data_io.load_seed(), "entries": out}
        again = copy.deepcopy(next(i for i in later["invoices"] if i["invoice_number"] == "QF-2304"))
        again.update(message_id="msg-next-day", invoice_number="QF-2399")
        again["email"]["received_at"] = "2026-12-14T09:00:00-08:00"
        later["invoices"] = [again]
        r = match(later, "2026-12-14")[0]
        self.assertTrue({"OVER_PO_QTY", "SHORT_RECEIPT_WAITING", "SHORT_RECEIPT"} & r.codes, r.codes)


# ---------- layout ----------
class Layout(unittest.TestCase):
    def test_every_tab_round_trips_through_sheet_rows(self):
        d = data_io.load_seed()
        cases = [(d["vendors"], layout.VENDORS), (d["receipts"], layout.RECEIPTS)]
        for records, cols in cases:
            back = layout.from_rows(FakeGoogle._as_sheets_returns(layout.to_rows(records, cols)), cols, "t")
            self.assertEqual(back, records)

    def test_pos_round_trip(self):
        pos = data_io.load_seed()["pos"]
        rows = FakeGoogle._as_sheets_returns(layout.to_rows(layout.flatten_pos(pos), layout.PO_LINES))
        self.assertEqual(layout.nest_pos(layout.from_rows(rows, layout.PO_LINES, "POs")), pos)

    def test_entries_round_trip(self):
        d = data_io.load_seed()
        out, _ = entries_mod.write_run(d["entries"], match(d), d["invoices"], d["pos"])
        e_rows = FakeGoogle._as_sheets_returns(layout.to_rows(out, layout.ENTRIES))
        l_rows = FakeGoogle._as_sheets_returns(layout.to_rows(layout.flatten_entry_lines(out), layout.ENTRY_LINES))
        back = layout.nest_entries(layout.from_rows(e_rows, layout.ENTRIES, "Entries"),
                                   layout.from_rows(l_rows, layout.ENTRY_LINES, "Entry lines"))
        for a, b in zip(out, back):
            self.assertEqual(a["lines"], b["lines"])
            self.assertEqual((a["invoice_number"], a["status"], a["total"]), (b["invoice_number"], b["status"], b["total"]))

    def test_hand_typed_cells_are_read(self):
        rows = [["Receipt ID", "PO number", "PO line", "Quantity received", "Date received", "Delivery note"],
                [" GR-9 ", "PO-10412", "1", "1,200", "12/11/2026"],
                ["", "", "", "", "", ""]]
        rec = layout.from_rows(rows, layout.RECEIPTS, "Receipts")
        self.assertEqual(rec, [{"receipt_id": "GR-9", "po_number": "PO-10412", "line_no": 1, "qty_received": 1200,
                                "date_received": "2026-12-11", "delivery_note": None}])

    def test_columns_can_be_moved(self):
        rows = [["PO line", "Receipt ID", "Delivery note", "PO number", "Date received", "Quantity received"],
                ["1", "GR-9", "DN", "PO-1", "2026-12-11", "5"]]
        self.assertEqual(layout.from_rows(rows, layout.RECEIPTS, "Receipts")[0]["po_number"], "PO-1")

    def test_bad_cell_names_tab_row_and_column(self):
        rows = [[h for _, h, _ in layout.RECEIPTS], ["GR-9", "PO-1", "1", "ten", "2026-12-11", ""]]
        with self.assertRaises(layout.LayoutError) as ctx:
            layout.from_rows(rows, layout.RECEIPTS, "Receipts")
        self.assertEqual(str(ctx.exception), 'Tab "Receipts", row 2, column "Quantity received": "ten" is not a number. The run stopped.')

    def test_bad_date_and_half_line_number(self):
        for row, words in ((["GR-9", "PO-1", "1", "5", "tomorrow", ""], "not a date"),
                           (["GR-9", "PO-1", "1.5", "5", "2026-12-11", ""], "not a whole number")):
            with self.subTest(words=words):
                with self.assertRaises(layout.LayoutError) as ctx:
                    layout.from_rows([[h for _, h, _ in layout.RECEIPTS], row], layout.RECEIPTS, "Receipts")
                self.assertIn(words, str(ctx.exception))

    def test_missing_column_stops_the_run(self):
        with self.assertRaises(layout.LayoutError) as ctx:
            layout.from_rows([["Receipt ID", "PO number"]], layout.RECEIPTS, "Receipts")
        self.assertIn('no "PO line" column', str(ctx.exception))

    def test_money_keeps_its_cents(self):
        self.assertEqual(layout._cell("9.2", "money"), "9.20")
        self.assertEqual(layout._cell("$1,104", "money"), "1104.00")


# ---------- Settings Doc ----------
class SettingsDoc(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(settings_mod.DEFAULT_PATH.read_text())
        self.g = FakeGoogle()
        self.g.write_doc_html("settings_doc", settings_doc.to_html(self.data))

    def load(self):
        return settings_doc.parse_tables(settings_doc.tables_from_docs_json(self.g.read_doc("settings_doc")))

    def test_the_doc_gives_the_same_settings_as_the_file(self):
        self.assertEqual(self.load(), settings_mod.load())

    def test_a_rule_edited_in_the_doc_changes_the_match(self):
        self.g.set_rule("Price tolerance (%)", "5")
        s = self.load()
        r = {x.invoice_number: x for x in match(data_io.load_seed(), s=s)}
        self.assertEqual(r["TH-4422"].posting, READY)

    def test_unreadable_value_in_the_doc_names_the_setting(self):
        self.g.set_rule("Price tolerance (%)", "two")
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            self.load()
        self.assertIn('"Price tolerance (%)" reads "two"', str(ctx.exception))

    def test_slack_user_id_comes_from_the_doc_and_a_doc_without_the_column_lets_nobody_approve(self):
        self.assertEqual(self.load().contacts["ap_team"]["slack_user"], "U0DEMOMAYA")
        tables = settings_doc.tables_for(self.data)
        tables[3] = [row[:4] for row in tables[3]]
        self.assertEqual(settings_doc.parse_tables(tables).contacts["ap_team"]["slack_user"], "")

    def test_missing_table_or_row_stops_the_run(self):
        tables = settings_doc.tables_for(self.data)
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            settings_doc.parse_tables(tables[:3])
        self.assertIn("Role | Name | Email | Slack channel", str(ctx.exception))
        tables[1] = [r for r in tables[1] if not r[0].startswith("Quantity")]
        with self.assertRaises(settings_mod.SettingsError) as ctx:
            settings_doc.parse_tables(tables)
        self.assertIn('no "Quantity tolerance (%)" row', str(ctx.exception))

    def test_tables_can_be_in_any_order(self):
        tables = list(reversed(settings_doc.tables_for(self.data)))
        self.assertEqual(settings_doc.parse_tables(tables), settings_mod.load())

    def test_html_escapes_text(self):
        d = copy.deepcopy(self.data)
        d["client_name"] = "A & B <Co>"
        self.assertIn("A &amp; B &lt;Co&gt;", settings_doc.to_html(d))


# ---------- stores ----------
class Stores(unittest.TestCase):
    def test_local_store_full_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(folder=tmp)
            store.reset()
            _, data, results, counts = run_mod.run(store, "2026-12-11")
            self.assertEqual(counts["added"], 19)
            _, _, _, counts = run_mod.run(store, "2026-12-11")
            self.assertEqual(counts, {"added": 0, "updated": 19, "kept": 0})
            store.reset()
            self.assertEqual(store.load()["entries"], data_io.load_seed()["entries"])

    def test_google_store_full_cycle_gives_the_same_results_as_local(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        s, _, g_results, counts = run_mod.run(store, "2026-12-11")
        self.assertEqual(counts["added"], 19)
        local = {r.invoice_number: (r.posting, r.codes) for r in match(data_io.load_seed())}
        self.assertEqual({r.invoice_number: (r.posting, r.codes) for r in g_results}, local)
        self.assertEqual(len(g.tabs["bc_sheet"]["Entries"]), 1 + 21)
        _, _, _, counts = run_mod.run(store, "2026-12-11")
        self.assertEqual(counts, {"added": 0, "updated": 19, "kept": 0})

    def test_reset_keeps_the_real_slack_ids_in_the_live_doc(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        data = settings_doc.data_from_tables(settings_doc.tables_from_docs_json(g.read_doc("settings_doc")))
        data["contacts"]["ap_team"]["slack_user"] = "U0REALPERSON"
        data["rules"]["price_tolerance_pct"] = "5"
        g.write_doc_html("settings_doc", settings_doc.to_html(data))
        store.reset()
        s = store.load_settings()
        self.assertEqual(s.contacts["ap_team"]["slack_user"], "U0REALPERSON")  # kept
        self.assertEqual(str(s.rules.price_tolerance_pct), "2")                 # live edit undone

    def test_adding_a_receipt_row_in_the_sheet_clears_the_wait(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        g.tabs["receipts_sheet"]["Receipts"].append(["GR-5027", "PO-10412", "1", "60", "12/11/2026", "DN-LE-071"])
        _, _, results, _ = run_mod.run(store, "2026-12-11")
        self.assertEqual(next(r for r in results if r.invoice_number == "LE-0931").posting, READY)

    def test_a_typo_in_the_sheet_stops_the_run_with_a_clear_message(self):
        g = FakeGoogle()
        store = GoogleStore(google=g)
        store.reset()
        g.tabs["receipts_sheet"]["Receipts"][1][3] = "lots"
        with self.assertRaises(layout.LayoutError) as ctx:
            run_mod.run(store, "2026-12-11")
        self.assertIn('Tab "Receipts", row 2, column "Quantity received"', str(ctx.exception))

    def test_command_line_reports_a_stop_instead_of_crashing(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "settings.json"
            d = json.loads(settings_mod.DEFAULT_PATH.read_text())
            d["rules"]["approval_limit_usd"] = "lots"
            bad.write_text(json.dumps(d))
            store = LocalStore(folder=tmp, settings_path=bad)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                orig = run_mod.LocalStore
                run_mod.LocalStore = lambda: store
                try:
                    code = run_mod.main([])
                finally:
                    run_mod.LocalStore = orig
            self.assertEqual(code, 1)
            self.assertIn("Stopped:", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
