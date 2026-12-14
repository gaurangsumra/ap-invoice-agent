"""Step 3 live, tested with a stand-in Gmail that stores real email bytes and answers the same calls.
No account and no network: Claude is a stand-in too, answering from the exact PDF it is sent."""
import base64
import email
import json
import sys
import tempfile
import unittest
from email import policy
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, inbox, pdf, rails, settings as settings_mod, vendor_email, vendor_notes  # noqa: E402
from apagent.match import Matcher  # noqa: E402
from apagent.store import GoogleStore  # noqa: E402
from tests.test_reader import fields_from_seed  # noqa: E402
from tests.test_step2 import FakeGoogle  # noqa: E402

LE_OLD, LE_NEW = "msg-2026-12-11-le0944", "msg-2026-12-14-le0944"


class FakeGmail(FakeGoogle):
    """Messages kept as raw bytes. Supports the searches the agent uses."""

    def __init__(self):
        super().__init__()
        self.msgs, self.trash, self.sent, self.n = {}, set(), [], 0

    def insert_email(self, raw):
        self.n += 1
        self.msgs[f"g{self.n}"] = base64.urlsafe_b64decode(raw)

    def send_email(self, raw):
        self.sent.append(raw)
        self.insert_email(raw)  # mail to yourself lands in your own inbox

    def inbox_address(self):
        return "ap.agent.demo@example.com"

    def _parsed(self, gid):
        return email.message_from_bytes(self.msgs[gid], policy=policy.default)

    def list_messages(self, query):
        live = [g for g in self.msgs if g not in self.trash]
        if query.startswith("rfc822msgid:"):
            want = "<" + query.split(":", 1)[1] + ">"
            return [g for g in live if self._parsed(g)["Message-ID"] == want]
        assert query == inbox.PDF_QUERY, query
        return [g for g in live if any(p.get_filename() for p in self._parsed(g).walk())]

    def get_message(self, gid):
        m = self._parsed(gid)
        parts = [{"filename": p.get_filename() or "", "mimeType": p.get_content_type(),
                  "body": {"attachmentId": f"{gid}-a{i}"} if p.get_filename() else {}}
                 for i, p in enumerate([q for q in m.walk() if not q.is_multipart()])]
        return {"id": gid, "payload": {"headers": [{"name": k, "value": str(v)} for k, v in m.items()],
                                       "parts": parts}}

    def get_attachment(self, gid, att_id):
        i = int(att_id.rsplit("-a", 1)[1])
        return [p for p in self._parsed(gid).walk() if not p.is_multipart()][i].get_payload(decode=True)

    def trash_message(self, gid):
        self.trash.add(gid)


class FakeClaude:
    """Answers each PDF with what is printed on it, the way a correct read would."""

    def __init__(self):
        d = data_io.load_seed()
        vendors = {v["name"]: v for v in d["vendors"]}
        invoices = d["invoices"] + data_io.arrived_later(as_of="9999-12-31")
        self.answers = {pdf.render(i, vendors[i["vendor_name"]]): fields_from_seed(i) for i in invoices}
        self.calls = 0
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def add(self, inv):
        v = next(x for x in data_io.load_seed()["vendors"] if x["name"] == inv["vendor_name"])
        self.answers[pdf.render(inv, v)] = fields_from_seed(inv)

    def create(self, **kw):
        self.calls += 1
        b = base64.standard_b64decode(kw["messages"][0]["content"][0]["source"]["data"])
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text",
                                                                                text=json.dumps(self.answers[b]))])


def seed():
    d = data_io.load_seed()
    return d["invoices"], d["vendors"]


class Inbox(unittest.TestCase):
    def setUp(self):
        self.g = FakeGmail()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_seeding_places_20_emails_once(self):
        invoices, vendors = seed()
        self.assertEqual(inbox.ensure_seeded(self.g, invoices, vendors), 20)
        self.assertEqual(inbox.ensure_seeded(self.g, invoices, vendors), 0)
        self.assertEqual(len(self.g.msgs), 20)
        self.assertEqual(self.g.sent, [])  # placed, never sent

    def test_fetch_gives_each_pdf_with_its_email_facts_oldest_first(self):
        invoices, vendors = seed()
        inbox.ensure_seeded(self.g, invoices, vendors)
        got = inbox.fetch(self.g, "2026-12-11")
        self.assertEqual([m for _, _, m in got],
                         [i["message_id"] for i in sorted(invoices, key=lambda i: i["email"]["received_at"])])
        b, meta, mid = got[0]
        inv = min(invoices, key=lambda i: i["email"]["received_at"])
        self.assertEqual(b, pdf.render(inv, next(v for v in vendors if v["name"] == inv["vendor_name"])))
        self.assertEqual((meta["from"], meta["received_at"]), (inv["email"]["from"], inv["email"]["received_at"]))

    def test_the_revised_copy_arrives_only_when_the_run_reaches_dec_14(self):
        invoices, vendors = seed()
        later = data_io.arrived_later(as_of="9999-12-31")
        inbox.ensure_seeded(self.g, invoices, vendors)
        self.assertEqual(inbox.deliver_later(self.g, later, vendors, "2026-12-11"), 0)
        self.assertEqual(inbox.deliver_later(self.g, later, vendors, "2026-12-16"), 1)
        self.assertEqual(inbox.deliver_later(self.g, later, vendors, "2026-12-16"), 0)
        self.assertNotIn(LE_NEW, [m for *_, m in inbox.fetch(self.g, "2026-12-13")])
        self.assertIn(LE_NEW, [m for *_, m in inbox.fetch(self.g, "2026-12-16")])

    def test_the_agents_own_notes_are_never_read_as_invoices(self):
        invoices, vendors = seed()
        inbox.ensure_seeded(self.g, invoices, vendors)
        note = vendor_email.build(invoices[0], vendors[0])
        note.replace_header("Message-ID", "<note-1@example.example>")
        note[vendor_notes.NOTE_HEADER] = "QF-2291 UNREADABLE"
        self.g.insert_email(vendor_email.raw(note))
        self.assertEqual(len(inbox.fetch(self.g, "2026-12-11")), 20)

    def test_reset_trashes_only_demo_emails_added_later(self):
        invoices, vendors = seed()
        inbox.ensure_seeded(self.g, invoices, vendors)
        inbox.deliver_later(self.g, data_io.arrived_later(as_of="9999-12-31"), vendors, "2026-12-16")
        stranger = email.message.EmailMessage()
        stranger["From"], stranger["Message-ID"] = "Someone <a@gmail.com>", "<x1@gmail.com>"
        stranger.set_content("hello")
        stranger.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="x.pdf")
        self.g.insert_email(base64.urlsafe_b64encode(stranger.as_bytes()).decode())
        trashed, placed = inbox.reset(self.g, invoices, vendors)
        self.assertEqual((trashed, placed), (1, 0))
        left = {inbox.message_id_of(dict(self.g._parsed(gid).items()), gid)
                for gid in self.g.list_messages(inbox.PDF_QUERY)}
        self.assertNotIn(LE_NEW, left)
        self.assertIn("gmail-g22", left)  # a stranger's email is never touched

    def test_a_stranger_with_a_pdf_stops_the_run_at_the_dummy_guardrail(self):
        invoices, vendors = seed()
        inbox.ensure_seeded(self.g, invoices, vendors)
        stranger = email.message.EmailMessage()
        stranger["From"], stranger["Date"] = "Someone <a@gmail.com>", "Fri, 11 Dec 2026 12:00:00 -0800"
        stranger.set_content("see attached")
        stranger.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="x.pdf")
        self.g.insert_email(base64.urlsafe_b64encode(stranger.as_bytes()).decode())
        claude = FakeClaude()
        claude.answers[b"%PDF-1.4 x"] = {}
        invs = inbox.read_all(self.g, claude, self.tmp.name, "2026-12-11")
        with self.assertRaises(rails.RailError) as ctx:
            rails.check_dummy_only({"vendors": vendors, "invoices": invs})
        self.assertIn("a@gmail.com", str(ctx.exception))


class LiveStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.g = FakeGmail()
        self.claude = FakeClaude()
        self.store = GoogleStore(google=self.g, claude=self.claude, cache_dir=Path(self.tmp.name))
        self.store.reset()

    def tearDown(self):
        self.tmp.cleanup()

    def run_as_of(self, as_of):
        import run as run_mod
        return run_mod.run(self.store, as_of)

    def test_gmail_and_claude_give_the_same_results_as_the_seed(self):
        s, data, results, counts = self.run_as_of("2026-12-11")
        d = data_io.load_seed()
        expected = Matcher(settings_mod.load(), d["vendors"], d["pos"], d["receipts"], d["entries"],
                           "2026-12-11").match_all(d["invoices"])
        self.assertEqual([(r.message_id, r.posting, r.codes) for r in results],
                         [(r.message_id, r.posting, r.codes) for r in expected])
        self.assertEqual(counts["added"], 19)

    def test_each_pdf_is_read_by_claude_once_across_runs(self):
        self.run_as_of("2026-12-11")
        self.run_as_of("2026-12-11")
        self.assertEqual(self.claude.calls, 20)

    def test_dec_16_brings_the_revised_copy_and_reads_only_it(self):
        self.run_as_of("2026-12-11")
        _, data, results, _ = self.run_as_of("2026-12-16")
        self.assertEqual(len(results), 21)
        self.assertEqual(self.claude.calls, 21)

    def test_a_new_invoice_made_live_is_read_on_the_next_run_and_reset_removes_it(self):
        import agent
        from apagent import new_invoice
        s = self.store.load_settings()
        inv = new_invoice.make(self.store.load("2026-12-11"), s.client_name, "2026-12-11", "lumenford", qty="200")
        self.claude.add(inv)
        self.store.add_invoice(inv)
        _, _, results, _ = self.run_as_of("2026-12-11")
        r = next(x for x in results if x.invoice_number == "LE-0945")
        self.assertEqual(r.posting, "held")
        agent.handle("reset", self.store)
        _, _, results, _ = self.run_as_of("2026-12-11")
        self.assertNotIn("LE-0945", [x.invoice_number for x in results])


if __name__ == "__main__":
    unittest.main()
