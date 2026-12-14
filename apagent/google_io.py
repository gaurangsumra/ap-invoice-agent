"""Talking to Google: sign-in, the Drive files the agent owns, Sheets tabs and the Settings Doc.

Keys and tokens live in ~/.ap-agent/, outside Drive and outside the code. Nothing here prints them.
Access is the narrowest that works: drive.file lets the agent open only files it created itself,
and gmail.modify (used from step 3) covers placing and reading the test inbox's emails.
"""
import json
import os
from pathlib import Path

HOME = Path(os.environ.get("AP_AGENT_HOME", Path.home() / ".ap-agent"))
CLIENT_SECRET = HOME / "client_secret.json"
TOKEN = HOME / "token.json"
FILES = HOME / "files.json"
SCOPES = ["https://www.googleapis.com/auth/drive.file", "https://www.googleapis.com/auth/gmail.modify"]

FOLDER_NAME = "AP Agent demo"
TITLES = {
    "bc_sheet": "ERP (stand-in)",
    "receipts_sheet": "Warehouse receipts (stand-in)",
    "settings_doc": "AP Agent settings",
    "audit_sheet": "AP Agent audit log",
}
TABS = {"bc_sheet": ["Vendors", "POs", "Entries", "Entry lines"], "receipts_sheet": ["Receipts"]}
AUDIT_TAB = "Log"
AUDIT_WARNING = "The agent adds a row here for every action and decision. Rows are never edited or deleted."
URL = {"sheet": "https://docs.google.com/spreadsheets/d/{}/edit", "doc": "https://docs.google.com/document/d/{}/edit"}


class GoogleSetupError(RuntimeError):
    pass


def credentials(interactive=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES) if TOKEN.exists() else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif interactive:
        if not CLIENT_SECRET.exists():
            raise GoogleSetupError(f"No Google sign-in file at {CLIENT_SECRET}. See the setup steps in the PRD")
        creds = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES).run_local_server(port=0)
    else:
        raise GoogleSetupError("Not signed in to Google yet. Run: ~/.ap-agent/venv/bin/python setup_google.py")
    HOME.mkdir(mode=0o700, exist_ok=True)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    TOKEN.chmod(0o600)
    return creds


class Google:
    def __init__(self, interactive=False):
        from googleapiclient.discovery import build
        creds = credentials(interactive)
        self.drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        self.docs = build("docs", "v1", credentials=creds, cache_discovery=False)
        self.gmail = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.ids = json.loads(FILES.read_text()) if FILES.exists() else {}

    # ---------- files ----------
    def _save_ids(self):
        FILES.write_text(json.dumps(self.ids, indent=2), encoding="utf-8")

    def ensure_files(self):
        """Create the folder, both Sheets and the Settings Doc once. Later runs reuse them, so links never change."""
        if "folder" not in self.ids:
            f = self.drive.files().create(body={"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"},
                                          fields="id").execute()
            self.ids["folder"] = f["id"]
        for key in ("bc_sheet", "receipts_sheet"):
            if key not in self.ids:
                body = {"properties": {"title": TITLES[key]},
                        "sheets": [{"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}} for t in TABS[key]]}
                s = self.sheets.spreadsheets().create(body=body, fields="spreadsheetId").execute()
                self.ids[key] = s["spreadsheetId"]
                self._move_to_folder(self.ids[key])
        if "settings_doc" not in self.ids:
            from googleapiclient.http import MediaInMemoryUpload
            media = MediaInMemoryUpload(b"<html><body><p>Settings</p></body></html>", mimetype="text/html")
            d = self.drive.files().create(body={"name": TITLES["settings_doc"], "parents": [self.ids["folder"]],
                                                "mimeType": "application/vnd.google-apps.document"},
                                          media_body=media, fields="id").execute()
            self.ids["settings_doc"] = d["id"]
        self._save_ids()
        self.ensure_audit_sheet()
        return self.links()

    def _move_to_folder(self, file_id):
        """A new Sheet lands in My Drive. Move it: a Drive file has one parent, so remove the old one."""
        old = self.drive.files().get(fileId=file_id, fields="parents").execute(num_retries=3).get("parents", [])
        self.drive.files().update(fileId=file_id, addParents=self.ids["folder"],
                                  removeParents=",".join(old), fields="id").execute(num_retries=3)

    def ensure_audit_sheet(self, header=None):
        """The audit log Sheet, made once: one "Log" tab, header row bold and frozen, and a protection that warns
        anyone about to edit a row. Later calls reuse it, so its link never changes."""
        if "audit_sheet" in self.ids:
            return self.ids["audit_sheet"]
        from . import audit
        if "folder" not in self.ids:
            raise GoogleSetupError("The AP Agent demo folder does not exist yet. Run: ~/.ap-agent/venv/bin/python setup_google.py")
        body = {"properties": {"title": TITLES["audit_sheet"]},
                "sheets": [{"properties": {"title": AUDIT_TAB, "gridProperties": {"frozenRowCount": 1}}}]}
        s = self.sheets.spreadsheets().create(body=body, fields="spreadsheetId,sheets.properties").execute()
        sid, tab_id = s["spreadsheetId"], s["sheets"][0]["properties"]["sheetId"]
        self._move_to_folder(sid)
        self.sheets.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{AUDIT_TAB}'!A1", valueInputOption="RAW",
            body={"values": [header or audit.HEADER]}).execute(num_retries=3)
        self.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [
            {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold"}},
            {"addProtectedRange": {"protectedRange": {"range": {"sheetId": tab_id}, "warningOnly": True,
                                                      "description": AUDIT_WARNING}}},
        ]}).execute(num_retries=3)
        self.ids["audit_sheet"] = sid
        self._save_ids()
        return sid

    def links(self):
        out = {}
        for key, title in TITLES.items():
            if key in self.ids:
                kind = "doc" if key == "settings_doc" else "sheet"
                out[title] = URL[kind].format(self.ids[key])
        return out

    def tab_ids(self, key):
        """{tab title: sheetId} for one Sheet, asked once per process. A link to a tab needs its sheetId."""
        cache = self.__dict__.setdefault("_tab_ids", {})
        if key not in cache:
            meta = self.sheets.spreadsheets().get(spreadsheetId=self._id(key), fields="sheets.properties").execute(
                num_retries=3)
            cache[key] = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
        return cache[key]

    def range_link(self, key, tab, first_row, last_row, last_col):
        """A link that opens the Sheet on one tab with those rows selected."""
        return (URL["sheet"].format(self._id(key)) + f"#gid={self.tab_ids(key)[tab]}"
                f"&range=A{first_row}:{last_col}{last_row}")

    def tab_link(self, key, tab):
        """A link that opens the Sheet on one tab."""
        return URL["sheet"].format(self._id(key)) + f"#gid={self.tab_ids(key)[tab]}"

    def _id(self, key):
        if key not in self.ids:
            raise GoogleSetupError(f"{TITLES[key]} does not exist yet. Run: ~/.ap-agent/venv/bin/python setup_google.py")
        return self.ids[key]

    # ---------- Sheets ----------
    def write_tabs(self, key, tabs):
        sid = self._id(key)
        meta = self.sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties").execute(num_retries=3)
        have = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
        add = [{"addSheet": {"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}}}
               for t in tabs if t not in have]
        if add:
            reply = self.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": add}).execute(num_retries=3)
            for r in reply.get("replies", []):
                p = r["addSheet"]["properties"]
                have[p["title"]] = p["sheetId"]
        self.sheets.spreadsheets().values().batchClear(
            spreadsheetId=sid, body={"ranges": [f"'{t}'" for t in tabs]}).execute(num_retries=3)
        self.sheets.spreadsheets().values().batchUpdate(spreadsheetId=sid, body={
            "valueInputOption": "RAW",
            "data": [{"range": f"'{t}'!A1", "values": rows} for t, rows in tabs.items()]}).execute(num_retries=3)
        bold = [{"repeatCell": {"range": {"sheetId": have[t], "startRowIndex": 0, "endRowIndex": 1},
                                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                "fields": "userEnteredFormat.textFormat.bold"}} for t in tabs]
        self.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": bold}).execute(num_retries=3)

    def append_rows(self, key, tab, rows):
        """Add rows under the last one. RAW, so a cell that starts with = stays text and is never run as a formula."""
        if key == "audit_sheet":
            self.ensure_audit_sheet()
        self.sheets.spreadsheets().values().append(
            spreadsheetId=self._id(key), range=f"'{tab}'!A1", valueInputOption="RAW",
            insertDataOption="INSERT_ROWS", body={"values": rows}).execute()

    def replace_tab(self, key, tab, rows):
        """Clear one tab and write rows into it, RAW. Two calls once the tab exists. The first call in a process
        checks the tab is there and adds it, header bold and frozen, if not."""
        sid = self._id(key)
        ready = self.__dict__.setdefault("_tabs_ready", set())
        if (key, tab) not in ready:
            meta = self.sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties").execute(num_retries=3)
            have = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
            if tab not in have:
                reply = self.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [
                    {"addSheet": {"properties": {"title": tab, "gridProperties": {"frozenRowCount": 1}}}}]}).execute(num_retries=3)
                tab_id = reply["replies"][0]["addSheet"]["properties"]["sheetId"]
                self.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [
                    {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                    "fields": "userEnteredFormat.textFormat.bold"}}]}).execute(num_retries=3)
            ready.add((key, tab))
        self.sheets.spreadsheets().values().clear(spreadsheetId=sid, range=f"'{tab}'", body={}).execute(num_retries=3)
        self.sheets.spreadsheets().values().update(spreadsheetId=sid, range=f"'{tab}'!A1", valueInputOption="RAW",
                                                   body={"values": rows}).execute(num_retries=3)

    def read_tabs(self, key, tabs):
        sid = self._id(key)
        got = self.sheets.spreadsheets().values().batchGet(
            spreadsheetId=sid, ranges=[f"'{t}'" for t in tabs], valueRenderOption="FORMATTED_VALUE").execute(num_retries=3)
        return {t: vr.get("values", []) for t, vr in zip(tabs, got.get("valueRanges", []))}

    # ---------- Docs ----------
    def read_doc(self, key):
        return self.docs.documents().get(documentId=self._id(key)).execute(num_retries=3)

    def write_doc_html(self, key, html_text):
        from googleapiclient.http import MediaInMemoryUpload
        media = MediaInMemoryUpload(html_text.encode("utf-8"), mimetype="text/html")
        self.drive.files().update(fileId=self._id(key), media_body=media, fields="id").execute(num_retries=3)

    # ---------- Gmail ----------
    def inbox_address(self):
        """The test inbox's own address, asked of Gmail so it is never typed into a file."""
        return self.gmail.users().getProfile(userId="me").execute(num_retries=3)["emailAddress"]

    def send_email(self, raw_message):
        """Send one email. Only vendor_notes.deliver calls this, after its address check."""
        return self.gmail.users().messages().send(userId="me", body={"raw": raw_message}).execute()

    def insert_email(self, raw_message):
        """Place one dummy vendor email straight into the test inbox, as if it had arrived. Nothing is sent."""
        return self.gmail.users().messages().insert(
            userId="me", body={"raw": raw_message, "labelIds": ["INBOX", "UNREAD"]},
            internalDateSource="dateHeader").execute()

    def list_messages(self, query):
        """IDs of the inbox's messages that match a Gmail search. Trash and spam are left out."""
        ids, page = [], None
        while True:
            r = self.gmail.users().messages().list(userId="me", q=query, pageToken=page, maxResults=100).execute(num_retries=3)
            ids += [m["id"] for m in r.get("messages", [])]
            page = r.get("nextPageToken")
            if not page:
                return ids

    def get_message(self, gmail_id):
        return self.gmail.users().messages().get(userId="me", id=gmail_id, format="full").execute(num_retries=3)

    def get_attachment(self, gmail_id, attachment_id):
        import base64
        r = self.gmail.users().messages().attachments().get(
            userId="me", messageId=gmail_id, id=attachment_id).execute(num_retries=3)
        return base64.urlsafe_b64decode(r["data"])

    def trash_message(self, gmail_id):
        """Move to trash (recoverable for 30 days). Only inbox.reset calls this, and only for demo emails."""
        return self.gmail.users().messages().trash(userId="me", id=gmail_id).execute()
