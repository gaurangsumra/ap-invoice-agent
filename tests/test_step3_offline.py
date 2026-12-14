"""Step 3 parts that need no account: invoice PDFs and the vendor emails that carry them."""
import base64
import email
import re
import sys
import unittest
from email import policy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, pdf, rails, vendor_email  # noqa: E402


def seed():
    d = data_io.load_seed()
    return d, {v["name"]: v for v in d["vendors"]}


class Pdfs(unittest.TestCase):
    def test_every_invoice_renders_a_valid_pdf(self):
        d, vendors = seed()
        for inv in d["invoices"] + data_io.arrived_later(as_of="2026-12-31"):
            with self.subTest(invoice=inv["invoice_number"]):
                b = pdf.render(inv, vendors[inv["vendor_name"]])
                self.assertTrue(b.startswith(b"%PDF-1.4") and b.rstrip().endswith(b"%%EOF"))
                xref = int(re.search(rb"startxref\n(\d+)", b).group(1))
                self.assertEqual(b[xref:xref + 4], b"xref")
                for n, off in enumerate(re.findall(rb"(\d{10}) 00000 n", b), start=1):
                    self.assertTrue(b[int(off):].startswith(f"{n} 0 obj".encode()))

    def test_the_page_carries_every_field_the_match_needs(self):
        d, vendors = seed()
        inv = next(i for i in d["invoices"] if i["invoice_number"] == "BS-1195")
        text = " ".join(t for *_, t in pdf.invoice_lines(inv, vendors[inv["vendor_name"]]))
        for needed in ("BS-1195", "2026-12-01", "PO-10413", "BS-FB14", "100", "EA", "$54.00", "$5,400.00", "USD"):
            self.assertIn(needed, text)

    def test_same_invoice_same_bytes(self):
        d, vendors = seed()
        inv = d["invoices"][0]
        self.assertEqual(pdf.render(inv, vendors[inv["vendor_name"]]), pdf.render(inv, vendors[inv["vendor_name"]]))

    def test_invoice_with_no_po_number_still_renders(self):
        d, vendors = seed()
        inv = next(i for i in d["invoices"] if i["invoice_number"] == "FP-5534")
        self.assertIsNone(inv["po_number"])
        self.assertTrue(pdf.render(inv, vendors[inv["vendor_name"]]).startswith(b"%PDF"))

    def test_brackets_in_text_cannot_break_the_pdf(self):
        d, vendors = seed()
        inv = dict(d["invoices"][0], invoice_number="A(1)\\B")
        b = pdf.render(inv, vendors[inv["vendor_name"]])
        self.assertIn(rb"(A\(1\)\\B)", b)

    def test_page_says_it_is_a_dummy(self):
        d, vendors = seed()
        text = " ".join(t for *_, t in pdf.invoice_lines(d["invoices"][0], vendors[d["invoices"][0]["vendor_name"]]))
        self.assertIn("Dummy invoice", text)
        rails.check_copy([text])


class Emails(unittest.TestCase):
    def test_each_email_has_the_vendor_sender_subject_date_and_one_pdf(self):
        d, vendors = seed()
        for inv in d["invoices"] + data_io.arrived_later(as_of="2026-12-31"):
            with self.subTest(invoice=inv["invoice_number"]):
                msg = vendor_email.build(inv, vendors[inv["vendor_name"]])
                back = email.message_from_bytes(base64.urlsafe_b64decode(vendor_email.raw(msg)), policy=policy.default)
                self.assertEqual(back["From"], inv["email"]["from"])
                self.assertEqual(back["Subject"], inv["email"]["subject"])
                self.assertEqual(back["Message-ID"], f"<{inv['message_id']}@ap-agent-seed.example>")
                pdfs = [p for p in back.iter_attachments() if p.get_content_type() == "application/pdf"]
                self.assertEqual(len(pdfs), 1)
                self.assertTrue(pdfs[0].get_content().startswith(b"%PDF"))
                self.assertEqual(back["Date"].datetime.isoformat(), inv["email"]["received_at"])

    def test_senders_are_dummy_addresses(self):
        d, vendors = seed()
        for inv in d["invoices"]:
            self.assertTrue(rails.DUMMY_DOMAIN.search(rails._address(inv["email"]["from"])))


if __name__ == "__main__":
    unittest.main()
