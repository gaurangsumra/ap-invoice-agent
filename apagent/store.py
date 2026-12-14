"""Where the agent reads and writes. Two stores with the same five calls:

    LocalStore   JSON files in data/run/. Works with no accounts, so the run and its tests work offline.
    GoogleStore  The ERP Sheet, the Warehouse receipts Sheet and the Settings Doc in Google Drive.

The match never knows which store it is using, so swapping Sheets for the real ERP later changes only this file.
"""
import csv
import json
import shutil
import threading
from pathlib import Path

from . import audit, data_io, inbox, layout, settings as settings_mod, settings_doc

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / "data" / "run"
SEED_FILES = ("vendors", "pos", "receipts", "invoices", "entries", "later")
_audit_lock = threading.Lock()


class LocalStore:
    name = "local files"

    def __init__(self, folder=RUN_DIR, seed=data_io.SEED, settings_path=settings_mod.DEFAULT_PATH):
        self.folder, self.seed, self.settings_path = Path(folder), Path(seed), Path(settings_path)

    def reset(self):
        """Put back the starting data. Entries go back to the two already on record."""
        self.folder.mkdir(parents=True, exist_ok=True)
        for name in SEED_FILES:
            shutil.copyfile(self.seed / f"{name}.json", self.folder / f"{name}.json")
        (self.folder / "corrections.json").unlink(missing_ok=True)  # a reset clears the corrections
        (self.folder / "runs.json").unlink(missing_ok=True)         # and the run log
        # The audit log stays: a reset is one more row in it, never a fresh start

    @property
    def audit_path(self):
        return self.folder / "audit_log.csv"

    def append_audit(self, rows):
        """Rows go on the end of the CSV. Nothing here rewrites or removes a row."""
        with _audit_lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            new = not self.audit_path.exists()
            with open(self.audit_path, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(audit.HEADER)
                w.writerows(audit.as_cells(r, csv_file=True) for r in rows)

    def load_audit(self):
        if not self.audit_path.exists():
            return []
        with open(self.audit_path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    @property
    def status_path(self):
        return self.folder / "invoice_status.csv"

    def refresh_status(self):
        """Rebuild invoice_status.csv from the log. It is a view of the log, so it is rewritten whole."""
        with _audit_lock:
            rows = audit.status_rows(self.load_audit())
            tmp = self.status_path.with_suffix(".tmp")
            with open(tmp, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(audit.STATUS_HEADER)
                w.writerows(["'" + c if c[:1] in ("=", "+", "-", "@") else c for c in row] for row in rows)
            tmp.replace(self.status_path)

    def load_status(self):
        if not self.status_path.exists():
            return []
        with open(self.status_path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def load_settings(self):
        return settings_mod.load(self.settings_path)

    def load(self, as_of=None):
        if not (self.folder / "later.json").exists():
            self.reset()
        return data_io.load_seed(self.folder, as_of)

    def load_entries(self):
        if not (self.folder / "later.json").exists():
            self.reset()
        return json.loads((self.folder / "entries.json").read_text(encoding="utf-8"))

    def load_corrections(self):
        path = self.folder / "corrections.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def save_corrections(self, rows):
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "corrections.json.tmp"
        tmp.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.folder / "corrections.json")

    @property
    def runs_path(self):
        return self.folder / "runs.json"

    def load_runs(self):
        return _read_json(self.runs_path, [])

    def save_runs(self, rows):
        _write_json(self.runs_path, rows)

    def add_invoice(self, inv):
        """A dummy invoice made on request (new_invoice.make) lands in the inbox. reset() takes it out again."""
        if not (self.folder / "later.json").exists():
            self.reset()
        path = self.folder / "invoices.json"
        inbox = json.loads(path.read_text(encoding="utf-8"))
        inbox.append(inv)
        tmp = self.folder / "invoices.json.tmp"
        tmp.write_text(json.dumps(inbox, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)

    def save_entries(self, entries):
        tmp = self.folder / "entries.json.tmp"
        tmp.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.folder / "entries.json")  # never a half-written file


class GoogleStore:
    """Reads and writes the Google stand-ins. Needs the one-time Google sign-in (setup_google.py).

    With a Claude client, invoices come from the test Gmail inbox, each PDF read by Claude (step 3 live).
    Without one, they come from the seed files, which keeps tests and rehearsals free and offline.
    """
    name = "Google Sheets and Docs"

    def __init__(self, google=None, claude=None, cache_dir=RUN_DIR / "read-cache", runs_path=None):
        from . import google_io
        self.g = google or google_io.Google()
        self.claude, self.cache_dir = claude, cache_dir
        self.runs_path = runs_path   # the run log file. None keeps it in memory (tests)
        self._runs = []
        if claude is not None:
            self.name = "Google Sheets and Docs, invoices from Gmail"

    def reset(self):
        seed = data_io.load_seed()
        slack_users = self._live_slack_users()   # read first, so a Doc that cannot be read changes nothing
        self.g.write_tabs("bc_sheet", {
            "Vendors": layout.to_rows(seed["vendors"], layout.VENDORS),
            "POs": layout.to_rows(layout.flatten_pos(seed["pos"]), layout.PO_LINES),
            "Entries": layout.to_rows(seed["entries"], layout.ENTRIES),
            "Entry lines": layout.to_rows(layout.flatten_entry_lines(seed["entries"]), layout.ENTRY_LINES),
            "Corrections": layout.to_rows([], layout.CORRECTIONS),  # a reset clears the corrections
        })
        self.save_runs([])  # and the run log. The audit log Sheet is left as it is
        self.g.write_tabs("receipts_sheet", {"Receipts": layout.to_rows(seed["receipts"], layout.RECEIPTS)})
        with open(settings_mod.DEFAULT_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        for role, user in slack_users.items():
            data["contacts"][role]["slack_user"] = user  # real Slack people stay, everything else goes back
        self.g.write_doc_html("settings_doc", settings_doc.to_html(data))
        if self.claude is not None:
            inbox.reset(self.g, seed["invoices"], seed["vendors"])

    def _live_slack_users(self):
        """Slack user IDs already in the live Settings Doc. A reset keeps them, so approvals keep working.
        Reads only the Owners table, so a Doc missing a newer mismatch row still gives up its Slack IDs."""
        try:
            doc = self.g.read_doc("settings_doc")
        except Exception:  # noqa: BLE001 - no Doc yet: start from the file
            return {}
        try:
            contacts = settings_doc.contacts_from_tables(settings_doc.tables_from_docs_json(doc))
        except Exception as e:  # noqa: BLE001 - a Doc someone broke: say so rather than drop the IDs quietly
            raise settings_mod.SettingsError(
                f"Reset stopped before changing anything: the Owners table in the Settings Doc cannot be read ({e}). "
                f"Fix it, or note the Slack IDs, then reset again.") from None
        return {role: c["slack_user"] for role, c in contacts.items() if c.get("slack_user")}

    def load_settings(self):
        return settings_doc.parse_tables(settings_doc.tables_from_docs_json(self.g.read_doc("settings_doc")))

    def load(self, as_of=None):
        bc = self.g.read_tabs("bc_sheet", ["Vendors", "POs", "Entries", "Entry lines"])
        rc = self.g.read_tabs("receipts_sheet", ["Receipts"])
        self._rows = {"POs": bc["POs"], "Receipts": rc["Receipts"]}   # for links to the exact rows
        return {
            "vendors": layout.from_rows(bc["Vendors"], layout.VENDORS, "Vendors"),
            "pos": layout.nest_pos(layout.from_rows(bc["POs"], layout.PO_LINES, "POs")),
            "receipts": layout.from_rows(rc["Receipts"], layout.RECEIPTS, "Receipts"),
            "entries": layout.nest_entries(layout.from_rows(bc["Entries"], layout.ENTRIES, "Entries"),
                                           layout.from_rows(bc["Entry lines"], layout.ENTRY_LINES, "Entry lines")),
            "invoices": self._invoices(as_of),
        }

    def _invoices(self, as_of):
        if self.claude is None:
            return data_io.load_seed(as_of=as_of)["invoices"]
        seed = data_io.load_seed()
        inbox.ensure_seeded(self.g, seed["invoices"], seed["vendors"])
        inbox.deliver_later(self.g, data_io.arrived_later(as_of="9999-12-31"), seed["vendors"], as_of or "2026-12-11")
        return inbox.read_all(self.g, self.claude, self.cache_dir, as_of or "2026-12-11")

    def document_records(self, results):
        """{message_id: {"po": {label, url} or None, "receipt": {label, url} or None}}: links that open the PO's lines
        in the ERP Sheet and its receipt rows in the Warehouse receipts Sheet. An invoice with no PO
        links the likely PO the agent found. {} if the links cannot be made, so cards still post."""
        try:
            rows = getattr(self, "_rows", None) or {
                "POs": self.g.read_tabs("bc_sheet", ["POs"])["POs"],
                "Receipts": self.g.read_tabs("receipts_sheet", ["Receipts"])["Receipts"]}
            po_col = [f for f, _, _ in layout.PO_LINES].index("po_number")
            rc_col = [f for f, _, _ in layout.RECEIPTS].index("po_number")
            rc_id = [f for f, _, _ in layout.RECEIPTS].index("receipt_id")
            last_po, last_rc = chr(64 + len(layout.PO_LINES)), chr(64 + len(layout.RECEIPTS))

            def at(table, col, value):
                return [i + 1 for i, row in enumerate(table) if i and len(row) > col and str(row[col]).strip() == value]

            out = {}
            for r in results:
                suggested = bool(r.proposed_po) and r.po_number in (None, "", r.proposed_po)
                po = r.po_number if r.po_number and not suggested and at(rows["POs"], po_col, r.po_number) else None
                label = po
                if not po and r.proposed_po and at(rows["POs"], po_col, r.proposed_po):
                    po, label = r.proposed_po, f"Likely PO {r.proposed_po}"   # the invoice has none: the agent's pick
                rec = {"po": None, "receipt": None}
                if po:
                    lines = at(rows["POs"], po_col, po)
                    rec["po"] = {"label": label, "url": self.g.range_link("bc_sheet", "POs", min(lines), max(lines), last_po)}
                    got = at(rows["Receipts"], rc_col, po)
                    if got:
                        ids = [rows["Receipts"][i - 1][rc_id] for i in got]
                        rec["receipt"] = {"label": ("Receipt " if len(ids) == 1 else "Receipts ") + ", ".join(ids),
                                          "url": self.g.range_link("receipts_sheet", "Receipts", min(got), max(got), last_rc)}
                out[r.message_id] = rec
            return out
        except Exception:  # noqa: BLE001 - links are a help, never a reason to stop a run
            return {}

    # ---------- links to where a step landed (Slack shows them on the card or row) ----------
    def entry_link(self, entries, vendor_id, invoice_number):
        """The invoice's row on the Entries tab, in the order save_entries writes them (header on row 1)."""
        i = next(i for i, e in enumerate(entries)
                 if e["vendor_id"] == vendor_id and e["invoice_number"] == invoice_number)
        return self.g.range_link("bc_sheet", "Entries", i + 2, i + 2, chr(64 + len(layout.ENTRIES)))

    def corrections_link(self):
        """The newest row on the Corrections tab."""
        n = len(self.load_corrections())
        return self.g.range_link("bc_sheet", "Corrections", n + 1, n + 1, chr(64 + len(layout.CORRECTIONS)))

    def audit_link(self):
        return self.g.tab_link("audit_sheet", "Log")

    def settings_link(self):
        return self.g.links().get("AP Agent settings")

    def load_entries(self):
        bc = self.g.read_tabs("bc_sheet", ["Entries", "Entry lines"])
        return layout.nest_entries(layout.from_rows(bc["Entries"], layout.ENTRIES, "Entries"),
                                   layout.from_rows(bc["Entry lines"], layout.ENTRY_LINES, "Entry lines"))

    def load_corrections(self):
        try:
            rows = self.g.read_tabs("bc_sheet", ["Corrections"])["Corrections"]
        except Exception:  # noqa: BLE001 - no Corrections tab yet means no corrections yet
            return []
        return layout.from_rows(rows, layout.CORRECTIONS, "Corrections") if rows else []

    def save_corrections(self, rows):
        self.g.write_tabs("bc_sheet", {"Corrections": layout.to_rows(rows, layout.CORRECTIONS)})

    def load_runs(self):
        if self.runs_path is None:
            return list(self._runs)
        return _read_json(self.runs_path, [])

    def save_runs(self, rows):
        if self.runs_path is None:
            self._runs = list(rows)
        else:
            _write_json(self.runs_path, rows)

    def append_audit(self, rows):
        """Rows go under the last one in the audit log Sheet, made on first use."""
        with _audit_lock:
            self.g.append_rows("audit_sheet", "Log", [audit.as_cells(r) for r in rows])

    def refresh_status(self):
        """Rebuild the Invoice status tab from the Log tab. The Log is never rewritten, only this view of it."""
        with _audit_lock:
            log = audit.as_dicts(self.g.read_tabs("audit_sheet", ["Log"])["Log"])
            self.g.replace_tab("audit_sheet", audit.STATUS_TAB, [audit.STATUS_HEADER] + audit.status_rows(log))

    def add_invoice(self, inv):
        """Place the dummy vendor email, PDF attached, in the test inbox. Read back once step 3 reads Gmail."""
        from . import vendor_email
        vendor = next(v for v in data_io.load_seed()["vendors"] if v["name"] == inv["vendor_name"])
        self.g.insert_email(vendor_email.raw(vendor_email.build(inv, vendor)))

    def save_entries(self, entries):
        self.g.write_tabs("bc_sheet", {
            "Entries": layout.to_rows(entries, layout.ENTRIES),
            "Entry lines": layout.to_rows(layout.flatten_entry_lines(entries), layout.ENTRY_LINES),
        })


def _read_json(path, default):
    if path is None or not Path(path).exists():
        return default
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
    tmp.replace(path)


def live_google():
    """The Google store with invoices read from Gmail by Claude. Keys come from ~/.ap-agent/.env."""
    import anthropic
    from . import secrets
    return GoogleStore(claude=anthropic.Anthropic(api_key=secrets.load()["ANTHROPIC_API_KEY"]),
                       runs_path=RUN_DIR / "runs_google.json")
