"""The calls the agent sends to Google, checked without a network or an account.

A recording stand-in replaces the Drive, Sheets and Docs clients, so these tests show exactly what would be sent.
They skip when the Google library is not installed (use ~/.ap-agent/venv/bin/python to run them).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import google_io  # noqa: E402

try:
    import googleapiclient  # noqa: F401
    HAVE_GOOGLE = True
except ImportError:
    HAVE_GOOGLE = False


def bare_google(ids=None):
    g = object.__new__(google_io.Google)
    g.drive, g.sheets, g.docs, g.gmail = mock.MagicMock(), mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
    g.ids = dict(ids or {})
    return g


class Calls(unittest.TestCase):
    def test_write_tabs_adds_missing_tabs_clears_writes_raw_and_bolds_headers(self):
        g = bare_google({"bc_sheet": "SID"})
        ss = g.sheets.spreadsheets.return_value
        ss.get.return_value.execute.return_value = {"sheets": [{"properties": {"title": "Entries", "sheetId": 1}}]}
        ss.batchUpdate.return_value.execute.return_value = {
            "replies": [{"addSheet": {"properties": {"title": "Entry lines", "sheetId": 2}}}]}
        g.write_tabs("bc_sheet", {"Entries": [["A"], ["x"]], "Entry lines": [["B"]]})
        add = ss.batchUpdate.call_args_list[0].kwargs["body"]["requests"]
        self.assertEqual([r["addSheet"]["properties"]["title"] for r in add], ["Entry lines"])
        clear = ss.values.return_value.batchClear.call_args.kwargs
        self.assertEqual(clear, {"spreadsheetId": "SID", "body": {"ranges": ["'Entries'", "'Entry lines'"]}})
        upd = ss.values.return_value.batchUpdate.call_args.kwargs["body"]
        self.assertEqual(upd["valueInputOption"], "RAW")
        self.assertEqual(upd["data"][0], {"range": "'Entries'!A1", "values": [["A"], ["x"]]})
        bold = ss.batchUpdate.call_args_list[1].kwargs["body"]["requests"]
        self.assertEqual({r["repeatCell"]["range"]["sheetId"] for r in bold}, {1, 2})

    def test_read_tabs_asks_for_values_as_shown_and_maps_tabs(self):
        g = bare_google({"receipts_sheet": "RID"})
        vals = g.sheets.spreadsheets.return_value.values.return_value
        vals.batchGet.return_value.execute.return_value = {"valueRanges": [{"values": [["h"], ["1"]]}, {}]}
        out = g.read_tabs("receipts_sheet", ["Receipts", "Empty"])
        self.assertEqual(out, {"Receipts": [["h"], ["1"]], "Empty": []})
        self.assertEqual(vals.batchGet.call_args.kwargs["valueRenderOption"], "FORMATTED_VALUE")

    def test_missing_file_gives_a_clear_message(self):
        with self.assertRaises(google_io.GoogleSetupError) as ctx:
            bare_google().read_tabs("bc_sheet", ["POs"])
        self.assertIn("setup_google.py", str(ctx.exception))

    @unittest.skipUnless(HAVE_GOOGLE, "Google library not installed here")
    def test_ensure_files_creates_each_file_once_and_keeps_links(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(google_io, "FILES", Path(tmp) / "files.json"):
            g = bare_google()
            g.drive.files.return_value.create.return_value.execute.side_effect = [{"id": "FOLDER"}, {"id": "DOC"}]
            g.drive.files.return_value.get.return_value.execute.return_value = {"parents": ["ROOT"]}
            g.sheets.spreadsheets.return_value.create.return_value.execute.side_effect = [
                {"spreadsheetId": "BC"}, {"spreadsheetId": "RC"},
                {"spreadsheetId": "AU", "sheets": [{"properties": {"sheetId": 7}}]}]
            links = g.ensure_files()
            self.assertEqual(json.loads((Path(tmp) / "files.json").read_text()),
                             {"folder": "FOLDER", "bc_sheet": "BC", "receipts_sheet": "RC", "settings_doc": "DOC",
                              "audit_sheet": "AU"})
            self.assertEqual(links["AP Agent audit log"], "https://docs.google.com/spreadsheets/d/AU/edit")
            self.assertEqual(links["AP Agent settings"], "https://docs.google.com/document/d/DOC/edit")
            moves = [c.kwargs for c in g.drive.files.return_value.update.call_args_list]
            self.assertEqual([(m["addParents"], m["removeParents"]) for m in moves], [("FOLDER", "ROOT")] * 3)
            doc_call = g.drive.files.return_value.create.call_args_list[1].kwargs
            self.assertEqual(doc_call["body"]["mimeType"], "application/vnd.google-apps.document")
            self.assertEqual(doc_call["body"]["parents"], ["FOLDER"])
            g.drive.reset_mock()
            g.sheets.reset_mock()
            g.ensure_files()  # second time: nothing new
            g.drive.files.return_value.create.assert_not_called()
            g.sheets.spreadsheets.return_value.create.assert_not_called()

    @unittest.skipUnless(HAVE_GOOGLE, "Google library not installed here")
    def test_audit_sheet_is_made_once_with_a_bold_header_and_an_edit_warning(self):
        from apagent import audit
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(google_io, "FILES", Path(tmp) / "files.json"):
            g = bare_google({"folder": "FOLDER"})
            ss = g.sheets.spreadsheets.return_value
            ss.create.return_value.execute.return_value = {"spreadsheetId": "AU", "sheets": [{"properties": {"sheetId": 7}}]}
            g.drive.files.return_value.get.return_value.execute.return_value = {"parents": ["ROOT"]}
            self.assertEqual(g.ensure_audit_sheet(), "AU")
            self.assertEqual(ss.create.call_args.kwargs["body"]["properties"]["title"], "AP Agent audit log")
            header = ss.values.return_value.update.call_args.kwargs
            self.assertEqual((header["range"], header["valueInputOption"]), ("'Log'!A1", "RAW"))
            self.assertEqual(header["body"]["values"], [audit.HEADER])
            reqs = ss.batchUpdate.call_args.kwargs["body"]["requests"]
            guard = next(r["addProtectedRange"]["protectedRange"] for r in reqs if "addProtectedRange" in r)
            self.assertTrue(guard["warningOnly"])
            self.assertEqual(guard["range"], {"sheetId": 7})
            ss.reset_mock()
            g.ensure_audit_sheet()
            ss.create.assert_not_called()

    def test_append_rows_adds_below_as_raw_text(self):
        g = bare_google({"audit_sheet": "AU"})
        g.append_rows("audit_sheet", "Log", [["=1+1", "x"]])
        call = g.sheets.spreadsheets.return_value.values.return_value.append.call_args.kwargs
        self.assertEqual(call, {"spreadsheetId": "AU", "range": "'Log'!A1", "valueInputOption": "RAW",
                                "insertDataOption": "INSERT_ROWS", "body": {"values": [["=1+1", "x"]]}})

    def test_replace_tab_adds_the_tab_once_then_clears_and_writes_raw(self):
        g = bare_google({"audit_sheet": "AU"})
        ss = g.sheets.spreadsheets.return_value
        ss.get.return_value.execute.return_value = {"sheets": [{"properties": {"title": "Log", "sheetId": 0}}]}
        ss.batchUpdate.return_value.execute.return_value = {
            "replies": [{"addSheet": {"properties": {"title": "Invoice status", "sheetId": 9}}}]}
        g.replace_tab("audit_sheet", "Invoice status", [["Invoice"], ["=X"]])
        self.assertEqual(ss.batchUpdate.call_args_list[0].kwargs["body"]["requests"][0]["addSheet"]["properties"]["title"],
                         "Invoice status")
        vals = ss.values.return_value
        self.assertEqual(vals.clear.call_args.kwargs["range"], "'Invoice status'")
        self.assertEqual(vals.update.call_args.kwargs["valueInputOption"], "RAW")
        ss.reset_mock()
        g.replace_tab("audit_sheet", "Invoice status", [["Invoice"]])
        ss.get.assert_not_called()
        ss.batchUpdate.assert_not_called()

    def test_send_email_sends_from_the_agents_own_account(self):
        g = bare_google()
        g.send_email("UkFX")
        users = g.gmail.users.return_value
        self.assertEqual(users.messages.return_value.send.call_args.kwargs, {"userId": "me", "body": {"raw": "UkFX"}})

    def test_inbox_address_is_asked_of_gmail(self):
        g = bare_google()
        g.gmail.users.return_value.getProfile.return_value.execute.return_value = {"emailAddress": "a@gmail.com"}
        self.assertEqual(g.inbox_address(), "a@gmail.com")

    def test_only_narrow_google_access_is_requested(self):
        self.assertEqual(sorted(google_io.SCOPES), ["https://www.googleapis.com/auth/drive.file",
                                                    "https://www.googleapis.com/auth/gmail.modify"])

    def test_keys_and_tokens_live_outside_drive(self):
        for p in (google_io.CLIENT_SECRET, google_io.TOKEN, google_io.FILES):
            self.assertNotIn("CloudStorage", str(p))


if __name__ == "__main__":
    unittest.main()
