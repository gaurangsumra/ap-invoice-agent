"""Step 2 and step 5: invoice entries on record in the ERP stand-in.

Step 2 writes one unposted entry per invoice the agent logged (duplicates excluded: they are flagged, never entered).
Step 5 marks an entry posted, and only for a matched invoice that a named person approved.

Entries are keyed on vendor plus invoice number. A rerun updates its own entries in place, so the same run twice
gives the same Entries tab. A posted entry is never changed by a rerun.
"""
import copy

from . import rails
from .match import DUPLICATE, HELD, READY, READY_LABEL, REPLACED, WAITING, _norm

UNPOSTED = "unposted"
POSTED = "posted"
RESULT_LABEL = {READY: READY_LABEL, WAITING: "Waiting for receipt", HELD: "Held, mismatch",
                DUPLICATE: "Held, duplicate", REPLACED: "Replaced by revised copy"}
APPROVER_LABEL = {"ap_team": "AP team", "ap_lead": "AP lead"}


def key(entry):
    return (entry["vendor_id"], _norm(entry["invoice_number"]))


def entry_for(result, invoice, pos_by_number):
    """Build the unposted entry for one logged invoice, or None when nothing should be entered."""
    if result.duplicate_of or result.posting == REPLACED or not result.vendor_id or not invoice.get("invoice_number"):
        return None  # the later copy of a duplicate is never entered, nor an earlier copy a revised invoice replaced
    po = pos_by_number.get(result.po_number or "")
    lines = []
    if po and po["vendor_id"] == result.vendor_id:  # count quantities only against the vendor's own PO
        by_sku = {_norm(ln["sku"]): ln["line_no"] for ln in po["lines"]}
        for ln in invoice.get("lines") or []:
            line_no = by_sku.get(_norm(ln.get("sku")))
            if line_no is not None and ln.get("qty") not in (None, ""):
                lines.append({"po_line": line_no, "sku": ln["sku"], "qty": ln["qty"]})
    return {
        "vendor_id": result.vendor_id,
        "invoice_number": invoice["invoice_number"],
        "po_number": result.po_number,
        "po_source": "Suggested by the agent, procurement to confirm" if result.proposed_po else "Invoice",
        "invoice_date": invoice.get("invoice_date"),
        "total": None if invoice.get("total") in (None, "") else str(invoice["total"]),
        "status": UNPOSTED,
        "posted_on": None,
        "posted_by": None,
        "match_result": RESULT_LABEL[result.posting],
        "approver": APPROVER_LABEL.get(result.approver, result.approver),
        "source_message_id": invoice.get("message_id"),
        "revision_requested_on": (result.replaces or {}).get("requested_on"),
        "replaces_message_id": (result.replaces or {}).get("old_message_id"),
        "lines": lines,
    }


def upsert(entries, new_entries):
    """Add new entries, or update this run's own entries in place. Returns (entries, counts).

    Never touches a posted entry. Never overwrites an entry that came from a different email, except with the
    revised copy the agent asked for, which replaces the held earlier copy. A request for a revised invoice,
    once recorded, stays on the entry across reruns.
    """
    out = copy.deepcopy(list(entries))
    index = {key(e): i for i, e in enumerate(out)}
    counts = {"added": 0, "updated": 0, "kept": 0}
    for e in new_entries:
        if e is None:
            continue
        k = key(e)
        if k not in index:
            index[k] = len(out)
            out.append(e)
            counts["added"] += 1
            continue
        old = out[index[k]]
        revised = e.get("replaces_message_id") and e["replaces_message_id"] == old.get("source_message_id")
        if old.get("status") == POSTED or (old.get("source_message_id") != e.get("source_message_id") and not revised):
            counts["kept"] += 1
            continue
        if not e.get("revision_requested_on") and old.get("revision_requested_on"):
            e = {**e, "revision_requested_on": old["revision_requested_on"]}
        out[index[k]] = e
        counts["updated"] += 1
    return out, counts


def record_vendor_notes(entries, effects, today):
    """After vendor notes are emailed: mark each entry "revised invoice requested" with today's date, so the
    vendor's revised copy is recognized when it arrives. Returns (entries, how many were marked)."""
    out = copy.deepcopy(list(entries))
    marked = 0
    for fx in effects:
        if fx.kind != "send_note" or fx.email is None or not fx.message_id:
            continue
        for e in out:
            if e.get("source_message_id") == fx.message_id and e.get("status") != POSTED:
                e["revision_requested_on"] = str(today)
                marked += 1
    return out, marked


def write_run(entries, results, invoices, pos):
    """Step 2 for a whole batch: one entry per logged invoice that is not a duplicate."""
    rails.check_complete(invoices, results)
    pos_by_number = {p["po_number"]: p for p in pos}
    by_message = {i.get("message_id"): i for i in invoices}
    new = [entry_for(r, by_message[r.message_id], pos_by_number) for r in results]
    return upsert(entries, new)


def post(entries, result, decision, today, settings):
    """Step 5: post one approved, matched invoice. Returns (entries, posted_now)."""
    rails.check_can_post(result, decision, settings)
    out = copy.deepcopy(list(entries))
    for e in out:
        if e["vendor_id"] == result.vendor_id and _norm(e["invoice_number"]) == _norm(result.invoice_number):
            if e["status"] == POSTED:
                return out, False
            if e.get("match_result") != READY_LABEL:
                raise rails.RailError(f"{result.invoice_number} is now \"{e.get('match_result')}\" on record, not "
                                      f"matched, so it cannot post. Decide it in the newest run")
            e.update(status=POSTED, posted_on=str(today), posted_by=decision["by"])
            return out, True
    raise rails.RailError(f"{result.invoice_number} has no entry on record, so it cannot post. Run step 2 first")
