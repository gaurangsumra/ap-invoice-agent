"""Live changes a reviewer may ask for: the words after /ap-run, a new dummy invoice on request, and reset."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import commands, data_io, new_invoice, rails, settings as settings_mod  # noqa: E402
from apagent.match import HELD, READY, Matcher  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402
import agent  # noqa: E402


def make(**kw):
    d = data_io.load_seed()
    return new_invoice.make(d, "Halbrook", kw.pop("as_of", "2026-12-11"), **kw)


def match_one(inv, as_of="2026-12-11"):
    s = settings_mod.load()
    d = data_io.load_seed()
    return Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], as_of).match_all(d["invoices"] + [inv])[-1]


class Words(unittest.TestCase):
    def test_plain_run_and_dates(self):
        self.assertEqual((commands.parse("").kind, commands.parse("").as_of), ("run", "2026-12-11"))
        for text in ("as of Dec 16", "as of december 16", "as of 2026-12-16", "as of 12/16", "AS OF Dec 16 2026"):
            with self.subTest(text=text):
                c = commands.parse(text)
                self.assertEqual((c.kind, c.as_of), ("run", "2026-12-16"))

    def test_reset_help_and_nonsense(self):
        self.assertEqual(commands.parse("reset").kind, "reset")
        self.assertEqual(commands.parse("help").kind, "help")
        c = commands.parse("make me a sandwich")
        self.assertEqual(c.kind, "help")
        self.assertIn('Did not understand "make me a sandwich"', c.problem)
        self.assertIn("could not read the date", commands.parse("as of someday").problem.lower())

    def test_new_invoice_words(self):
        c = commands.parse("new invoice from Lumenford qty 200 price 6.90 po PO-10417 blank date as of Dec 14")
        self.assertEqual((c.kind, c.as_of), ("new_invoice", "2026-12-14"))
        self.assertEqual(c.invoice, {"vendor": "Lumenford", "qty": "200", "price": "6.90", "po": "PO-10417",
                                     "blank": ["date"]})
        self.assertTrue(commands.parse("new invoice tindlewood no po").invoice["no_po"])
        self.assertEqual(commands.parse("new invoice").kind, "help")
        self.assertIn('"colour"', commands.parse("new invoice lumenford colour red").problem)

    def test_help_text_follows_the_copy_rules(self):
        rails.check_copy([commands.HELP])


class NewInvoice(unittest.TestCase):
    def test_nothing_named_copies_the_latest_open_po_and_matches(self):
        inv = make(vendor="lumenford")
        self.assertEqual((inv["invoice_number"], inv["po_number"], inv["total"]), ("LE-0945", "PO-10417", "960.00"))
        self.assertEqual(match_one(inv).posting, READY)

    def test_more_than_ordered_is_held_on_quantity(self):
        r = match_one(make(vendor="lumenford", qty="200"))
        self.assertEqual(r.posting, HELD)
        self.assertTrue({"OVER_PO_QTY", "OVER_RECEIPT"} & r.codes or "SHORT_RECEIPT_WAITING" in r.codes, r.codes)

    def test_price_and_po_and_blank_each_reach_the_right_check(self):
        self.assertEqual(match_one(make(vendor="lumenford", price="7.40")).codes, {"PRICE_ABOVE"})
        self.assertEqual(match_one(make(vendor="lumenford", blank=["date"])).codes, {"UNREADABLE"})
        self.assertEqual(match_one(make(vendor="tindlewood", po="PO-10417")).codes, {"VENDOR_DIFFERS"})
        self.assertIn("MISSING_PO", match_one(make(vendor="lumenford", no_po=True)).codes)

    def test_reusing_a_number_is_a_duplicate(self):
        self.assertEqual(match_one(make(vendor="lumenford", number="LE-0918")).codes, {"DUPLICATE"})

    def test_from_a_dummy_vendor_only_and_says_so(self):
        inv = make(vendor="V106")
        self.assertTrue(inv["email"]["from"].endswith("@lumenford-electrical.example>"))
        self.assertTrue(inv["added_live"])
        line = new_invoice.describe(make(vendor="lumenford", qty="200", blank=["date"]))
        self.assertEqual(line, "Added LE-0945 from Lumenford Electrical to the test inbox: 200 x Wall switch 20 A "
                               "at $6.40 = $1,280.00, PO-10417, left blank: date")
        rails.check_copy([line])

    def test_bad_requests_say_why(self):
        cases = [({"vendor": "bob"}, 'No dummy vendor called "Bob"'), ({"vendor": "lumen", "qty": "lots"}, "not a number"),
                 ({"vendor": "lumen", "qty": "0"}, "more than zero"), ({"vendor": "lumen", "qty": "1.5"}, "whole number"),
                 ({"vendor": "lumen", "po": "PO-1"}, "not in the PO list"), ({"vendor": "lumen", "blank": ["lines"]}, "blank")]
        for kw, says in cases:
            with self.subTest(kw=kw), self.assertRaises(new_invoice.NewInvoiceError) as ctx:
                make(**kw)
            self.assertIn(says, str(ctx.exception))


class Stores(unittest.TestCase):
    def test_add_then_run_then_reset_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(folder=tmp)
            store.reset()
            out = agent.handle("new invoice lumenford qty 200", store)
            self.assertTrue(out[0].startswith("Added LE-0945"))
            self.assertEqual(out[1], "Run /ap-run to process it.")
            self.assertIn("21 invoices received · 21 logged", agent.handle("", store)[1])
            self.assertIn("LE-0946", agent.handle("new invoice lumenford", store)[0])  # numbers keep counting
            agent.handle("reset", store)
            self.assertIn("20 invoices received · 20 logged", agent.handle("", store)[1])

    def test_a_bad_request_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(folder=tmp)
            store.reset()
            self.assertTrue(agent.handle("new invoice bob", store)[0].startswith("Stopped:"))
            self.assertEqual(len(store.load()["invoices"]), 20)
            self.assertTrue(agent.handle("as of tomorrow-ish", store)[0].startswith('Could not read the date'))

    def test_google_store_places_the_email_in_the_inbox_without_sending(self):
        g = mock.MagicMock()
        GoogleStore(google=g).add_invoice(make(vendor="lumenford"))
        raw = g.insert_email.call_args.args[0]
        import base64
        import email
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertIn("lumenford-electrical.example", msg["From"])
        self.assertEqual([p.get_content_type() for p in msg.walk() if p.get_filename()], ["application/pdf"])
        g.send_email.assert_not_called()


if __name__ == "__main__":
    unittest.main()
