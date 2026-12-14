"""Step 3: Claude reads an invoice PDF into fields. Code checks every field before the match uses it.

- Claude fills a fixed form (structured outputs), every field as text. It never adds anything up.
- Code parses each number and date. A field that can't be parsed is left blank, so the match flags it
  "Invoice usable" and the invoice still gets logged.
- Each PDF is read once. The answer is cached by the PDF's fingerprint, so a rerun costs nothing and gives
  the same fields.
- If Claude declines or the answer is cut off, the invoice is logged with blank fields instead of guessed.
"""
import base64
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import usage
from .layout import read_date

MODEL = "claude-opus-5-5"
PROMPT_VERSION = "2"   # 2: bank_account added (launch plan)
PROMPT = (
    "Read this vendor invoice and copy its fields exactly as printed. "
    "Copy numbers as they appear on the page, without doing any math. "
    "If a field is missing or unreadable, return an empty string for it. "
    "Do not guess a value that is not on the page."
)
_TEXT = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "invoice_number": _TEXT, "invoice_date": _TEXT, "po_number": _TEXT, "vendor_name": _TEXT,
        "bill_to": _TEXT, "currency": _TEXT, "total": _TEXT, "bank_account": _TEXT,
        "lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"sku": _TEXT, "description": _TEXT, "qty": _TEXT, "unit": _TEXT,
                           "unit_price": _TEXT, "amount": _TEXT},
            "required": ["sku", "description", "qty", "unit", "unit_price", "amount"],
            "additionalProperties": False}},
    },
    "required": ["invoice_number", "invoice_date", "po_number", "vendor_name", "bill_to", "currency", "total",
                 "bank_account", "lines"],
    "additionalProperties": False,
}


class ReadError(RuntimeError):
    """Claude did not return a usable answer for this PDF."""


def fingerprint(pdf_bytes):
    return hashlib.sha256(pdf_bytes + PROMPT_VERSION.encode()).hexdigest()


def ask_claude(client, pdf_bytes):
    """One request: the PDF plus the instruction, answer constrained to SCHEMA."""
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                            "data": base64.standard_b64encode(pdf_bytes).decode("ascii")}},
            {"type": "text", "text": PROMPT},
        ]}],
    )
    usage.add("read", response, MODEL)  # counted whether or not the answer is usable: it was paid for
    if response.stop_reason in ("refusal", "max_tokens"):
        raise ReadError(f"Claude stopped with {response.stop_reason}")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise ReadError("Claude returned no fields")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ReadError("Claude returned fields that are not valid JSON") from None


def _num(raw, whole=False):
    text = str(raw or "").replace(",", "").replace("$", "").replace("USD", "").strip()
    if not text:
        return None
    try:
        v = Decimal(text)
    except InvalidOperation:
        return None
    if whole:
        return int(v) if v == v.to_integral_value() else None
    return f"{v:.2f}"


def _date(raw):
    try:
        return read_date(raw) if str(raw or "").strip() else None
    except ValueError:
        return None


def to_invoice(fields, email_meta, message_id):
    """Claude's text fields -> an invoice record in the shape the match reads. Unparseable values become blank."""
    lines = []
    for ln in fields.get("lines") or []:
        lines.append({"sku": (ln.get("sku") or "").strip() or None, "description": (ln.get("description") or "").strip(),
                      "qty": _num(ln.get("qty"), whole=True), "unit": (ln.get("unit") or "").strip(),
                      "unit_price": _num(ln.get("unit_price")), "amount": _num(ln.get("amount"))})
    return {
        "message_id": message_id,
        "email": email_meta,
        "invoice_number": (fields.get("invoice_number") or "").strip() or None,
        "vendor_name": (fields.get("vendor_name") or "").strip() or None,
        "invoice_date": _date(fields.get("invoice_date")),
        "po_number": (fields.get("po_number") or "").strip() or None,
        "bill_to": (fields.get("bill_to") or "").strip() or None,
        "currency": (fields.get("currency") or "").strip().upper() or None,
        "lines": lines,
        "total": _num(fields.get("total")),
        "bank_account": (fields.get("bank_account") or "").strip() or None,
    }


def read(pdf_bytes, email_meta, message_id, client, cache_dir):
    """Read one PDF, using the cache when this exact PDF was read before. Never raises: a failed read
    comes back as an invoice with blank fields, which the match flags as not usable."""
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    hit = cache / f"{fingerprint(pdf_bytes)}.json"
    if hit.exists():
        saved = json.loads(hit.read_text(encoding="utf-8"))
        if "_fields" in saved:  # saved with what the first read cost
            fields = saved["_fields"]
            usage.add_cached(saved.get("_first_read"))
        else:                   # an older cache file: fields only
            fields = saved
            usage.add_cached(None)
    else:
        with usage.meter() as this_read:
            try:
                fields = ask_claude(client, pdf_bytes)
            except ReadError:
                fields = None
        for record in this_read.calls:
            usage.add_call(record)  # pass the call up to the run's meter
        if fields is None:
            fields = {}
        else:
            first = this_read.calls[-1] if this_read.calls else None
            hit.write_text(json.dumps({"_fields": fields, "_first_read": first}, indent=2), encoding="utf-8")
    return to_invoice(fields, email_meta, message_id)
