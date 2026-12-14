"""Step 3 reading, tested with a stand-in for Claude. No key and no network are used.

The stand-in answers the way Claude's structured outputs do: one text block holding JSON in the form we asked for.
"""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, pdf, reader, settings as settings_mod  # noqa: E402
from apagent.match import READY, Matcher  # noqa: E402


def fields_from_seed(inv):
    """What a correct read of a seed invoice looks like: every value as printed text."""
    return {
        "invoice_number": inv["invoice_number"] or "", "invoice_date": inv["invoice_date"] or "",
        "po_number": inv["po_number"] or "", "vendor_name": inv["vendor_name"], "bill_to": inv["bill_to"],
        "currency": inv["currency"], "total": f"${float(inv['total']):,.2f}",
        "bank_account": inv.get("bank_account") or "",
        "lines": [{"sku": ln["sku"], "description": ln["description"], "qty": f"{ln['qty']:,}", "unit": ln["unit"],
                   "unit_price": f"${float(ln['unit_price']):,.2f}", "amount": f"${float(ln['amount']):,.2f}"}
                  for ln in inv["lines"]],
    }


class FakeClaude:
    def __init__(self, answers=None, stop_reason="end_turn", raw_text=None):
        self.calls = []
        self.answers = answers or {}
        self.stop_reason = stop_reason
        self.raw_text = raw_text
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        pdf_bytes = base64.standard_b64decode(kwargs["messages"][0]["content"][0]["source"]["data"])
        number = next(n for n in self.answers if n.encode() in pdf_bytes)
        text = self.raw_text if self.raw_text is not None else json.dumps(self.answers[number])
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)])


def seed_pdf(number):
    d = data_io.load_seed()
    inv = next(i for i in d["invoices"] if i["invoice_number"] == number)
    vendor = next(v for v in d["vendors"] if v["name"] == inv["vendor_name"])
    return inv, pdf.render(inv, vendor)


class Reading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_correct_read_gives_the_same_invoice_and_the_same_match_result(self):
        d = data_io.load_seed()
        answers = {i["invoice_number"]: fields_from_seed(i) for i in d["invoices"]}
        fake = FakeClaude(answers)
        vendors = {v["name"]: v for v in d["vendors"]}
        read = [reader.read(pdf.render(i, vendors[i["vendor_name"]]), i["email"], i["message_id"], fake, self.tmp.name)
                for i in d["invoices"]]
        s = settings_mod.load()
        a = Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all(d["invoices"])
        b = Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all(read)
        self.assertEqual([(r.invoice_number, r.posting, r.codes) for r in a],
                         [(r.invoice_number, r.posting, r.codes) for r in b])

    def test_request_sends_the_pdf_asks_for_the_form_and_uses_the_default_model(self):
        inv, b = seed_pdf("BS-1195")
        fake = FakeClaude({"BS-1195": fields_from_seed(inv)})
        reader.read(b, inv["email"], inv["message_id"], fake, self.tmp.name)
        call = fake.calls[0]
        self.assertEqual(call["model"], "claude-opus-5-5")
        self.assertEqual(call["output_config"]["format"]["schema"], reader.SCHEMA)
        doc = call["messages"][0]["content"][0]
        self.assertEqual((doc["type"], doc["source"]["media_type"]), ("document", "application/pdf"))
        self.assertNotIn("\n", doc["source"]["data"])

    def test_each_pdf_is_read_once(self):
        inv, b = seed_pdf("BS-1195")
        fake = FakeClaude({"BS-1195": fields_from_seed(inv)})
        first = reader.read(b, inv["email"], inv["message_id"], fake, self.tmp.name)
        second = reader.read(b, inv["email"], inv["message_id"], fake, self.tmp.name)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(first, second)

    def test_numbers_are_parsed_by_code(self):
        inv, b = seed_pdf("QF-2291")
        f = fields_from_seed(inv)
        r = reader.read(b, inv["email"], inv["message_id"], FakeClaude({"QF-2291": f}), self.tmp.name)
        self.assertEqual((r["total"], r["lines"][0]["qty"], r["lines"][0]["unit_price"]), ("1060.00", 2000, "0.42"))

    def test_an_unreadable_value_becomes_blank_and_the_match_flags_it(self):
        inv, b = seed_pdf("QF-2291")
        f = fields_from_seed(inv)
        f["lines"][0]["qty"] = "two thousand"
        f["invoice_date"] = "smudged"
        r = reader.read(b, inv["email"], inv["message_id"], FakeClaude({"QF-2291": f}), self.tmp.name)
        self.assertIsNone(r["lines"][0]["qty"])
        self.assertIsNone(r["invoice_date"])
        d = data_io.load_seed()
        res = Matcher(settings_mod.load(), d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all([r])[0]
        self.assertEqual(res.codes, {"UNREADABLE"})
        self.assertEqual(res.mismatches[0].owner, "vendor")

    def test_a_refusal_or_a_cut_off_answer_is_logged_not_guessed_and_not_cached(self):
        inv, b = seed_pdf("QF-2291")
        for stop in ("refusal", "max_tokens"):
            with self.subTest(stop=stop):
                fake = FakeClaude({"QF-2291": fields_from_seed(inv)}, stop_reason=stop)
                r = reader.read(b, inv["email"], inv["message_id"], fake, self.tmp.name)
                self.assertIsNone(r["invoice_number"])
                self.assertEqual(r["message_id"], inv["message_id"])
                self.assertEqual(list(Path(self.tmp.name).glob("*.json")), [])

    def test_bad_json_is_logged_not_guessed(self):
        inv, b = seed_pdf("QF-2291")
        r = reader.read(b, inv["email"], inv["message_id"], FakeClaude({"QF-2291": {}}, raw_text="not json"), self.tmp.name)
        self.assertIsNone(r["total"])

    def test_a_failed_read_still_counts_as_received_and_logged(self):
        d = data_io.load_seed()
        inv, b = seed_pdf("QF-2291")
        r = reader.read(b, inv["email"], inv["message_id"], FakeClaude({"QF-2291": {}}, stop_reason="refusal"), self.tmp.name)
        res = Matcher(settings_mod.load(), d["vendors"], d["pos"], d["receipts"], d["entries"], "2026-12-11").match_all([r])
        self.assertEqual(len(res), 1)
        self.assertNotEqual(res[0].posting, READY)

    def test_the_schema_is_text_only_so_the_model_does_no_math(self):
        props = reader.SCHEMA["properties"]
        self.assertTrue(all(p == {"type": "string"} for k, p in props.items() if k != "lines"))
        self.assertTrue(all(p == {"type": "string"} for p in props["lines"]["items"]["properties"].values()))


if __name__ == "__main__":
    unittest.main()
