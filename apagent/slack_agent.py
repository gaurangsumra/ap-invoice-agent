"""The AP Agent in Slack: what /ap-run, chat runs and every button do. slack_app.py only connects Slack's events to
these methods, so all of this runs in tests with a stand-in Slack client.

A run:  summary line in the channel -> in its thread, one card per mismatch with Approve, Reject and Edit draft,
        the draft note as a reply -> one Ready to post message for matched invoices, a button per invoice and
        no Approve all. A click acts at once: the note is sent or the invoice posted, and the card or row says so.
"""
import pickle
import re
import threading
from pathlib import Path
from dataclasses import dataclass, field

from . import audit, channels, commands, corrections, decisions, learning, new_invoice, notes, outcomes, rails, settings as settings_mod
from . import slack_blocks
from . import vendor_notes
from .layout import LayoutError
from .match import READY


@dataclass
class Card:
    n: int
    result: object
    finding: object
    settings: object
    as_of: str
    channel: str
    ts: str
    draft: bool
    thread_ts: str = None    # the run's thread, where corrections are acknowledged
    outcome: str = None
    link: str = None         # Open invoice: the email in the test inbox (Google store only)
    run: str = None          # the run that posted it, as the audit log names it
    records: dict = None     # links to the PO line and the receipt rows (Google store only)


@dataclass
class Ready:
    results: list
    settings: object
    as_of: str
    channel: str
    start: int
    part: tuple
    total: int
    outcomes: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)   # message_id -> Open invoice link
    run: str = None
    records: dict = None                         # message_id -> links to the PO line and receipt rows


class SlackAgent:
    def __init__(self, client, store_factory, channel, run_fn, inbox_address=None, secrets=(), state_path=None):
        self.client = client
        self.store_factory = store_factory   # returns the store each run reads and writes
        self.channel = channel
        self.run_fn = run_fn                 # run.run(store, as_of)
        self.inbox_address = inbox_address   # callable returning the test inbox, or None (vendor notes not sent)
        self.secrets = [s for s in secrets if s]
        self.cards = {}                      # notes.key -> Card
        self.ready_msgs = {}                 # Ready to post message ts -> Ready
        self.drafts = {}                     # notes.key -> current text
        self.agent_drafts = {}               # notes.key -> the agent's own template draft, before any learned wording
        self.learned_from = {}               # notes.key -> (who, invoice) whose rewrite the draft starts from
        self.draft_messages = {}             # notes.key -> (channel, ts)
        self.edited = set()                  # notes.key of drafts a person changed
        self.lock = threading.RLock()
        self.last_summary = None
        self.reply_to = None                 # (channel, thread ts) of the chat a run was asked for in, or None
        self.state_path = Path(state_path) if state_path else None  # buttons keep working after a restart
        self._load_state()

    # ---------- remembering buttons across restarts ----------
    STATE = ("cards", "ready_msgs", "drafts", "draft_messages", "edited", "last_summary", "agent_drafts", "learned_from")

    def _save_state(self):
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            pickle.dump({k: getattr(self, k) for k in self.STATE}, fh)
        tmp.replace(self.state_path)  # never a half-written file

    def _load_state(self):
        if not self.state_path or not self.state_path.exists():
            return
        try:
            with open(self.state_path, "rb") as fh:
                saved = pickle.load(fh)
        except Exception:  # noqa: BLE001 - an unreadable file only means older buttons say "earlier run"
            return
        for k in self.STATE:
            if k in saved:
                setattr(self, k, saved[k])

    # ---------- helpers ----------
    def _post(self, text, blocks=None, thread_ts=None, channel=None):
        r = self.client.chat_postMessage(channel=channel or self.channel, text=text, blocks=blocks,
                                         thread_ts=thread_ts, unfurl_links=False, unfurl_media=False)
        return r["channel"], r["ts"]

    def _safe(self, err):
        return rails.redact(str(err), self.secrets)

    def name_for(self, user_id, settings):
        for role in settings_mod.CONTACT_ROLES:
            c = settings.contacts.get(role) or {}
            if c.get("slack_user") == user_id:
                return c.get("name") or role
        try:
            u = self.client.users_info(user=user_id)["user"]
            return u.get("real_name") or u.get("name") or user_id
        except Exception:  # noqa: BLE001
            return user_id

    def _inbox(self):
        if not self.inbox_address:
            return None
        try:
            return self.inbox_address()
        except Exception:  # noqa: BLE001 - vendor notes then stay drafts, and the card says so
            return None

    def log(self, action, user_id=None, settings=None, name=None, **fields):
        """One row in the audit log, with the person's name and Slack ID when a person did it."""
        if user_id and not name:
            if settings is None:
                try:
                    settings = self.store_factory().load_settings()
                except Exception:  # noqa: BLE001 - the Slack ID still says who it was
                    settings = None
            name = self.name_for(user_id, settings) if settings is not None else user_id
        audit.record(self.store_factory(), [audit.row(action, who=name or audit.AGENT, slack_id=user_id or "",
                                                      **fields)])

    def forget(self):
        """After a reset, buttons on older messages say they are from an earlier run."""
        self.cards.clear()
        self.ready_msgs.clear()
        self.draft_messages.clear()
        self.edited.clear()
        self._save_state()

    # ---------- /ap-run ----------
    def command(self, text, user_id=None):
        """Returns the reply for the person who typed it. A run posts its own messages to the channel."""
        cmd = commands.parse(text)
        if cmd.kind == "help":
            return cmd.problem or commands.HELP
        store = self.store_factory()
        try:
            if cmd.kind == "reset":
                store.reset()
                self.forget()
                self.log("Reset the starting data", user_id, details="/ap-run reset. Every live change and added "
                         "invoice is undone. Earlier audit rows stay.")
                return "Starting data put back. Every live change and added invoice is undone."
            if cmd.kind == "new_invoice":
                s = store.load_settings()
                inv = new_invoice.make(store.load(cmd.as_of), s.client_name, cmd.as_of, **cmd.invoice)
                store.add_invoice(inv)
                self.log("Added a dummy invoice", user_id, settings=s, invoice=inv.get("invoice_number"),
                         vendor=inv.get("vendor_name"), details=f"/ap-run {text}. {new_invoice.describe(inv)}.")
                when = "" if cmd.as_of == commands.DEMO_DAY else f" as of {slack_blocks.day(cmd.as_of)}"
                return f"{new_invoice.describe(inv)}. Type /ap-run{when} to process it."
            if user_id:
                self.log("Asked for a run", user_id, details=f"/ap-run {text}".strip() + f". As of {cmd.as_of}.")
            self.run(store, cmd.as_of, cmd.period)
            return None
        except (new_invoice.NewInvoiceError, settings_mod.SettingsError, LayoutError, rails.RailError) as e:
            return f"Stopped: {self._safe(e)}"

    def run(self, store, as_of, period=None, thread=None):
        """thread: (channel, ts) to post the whole run into, such as the chat thread it was asked for in. Without
        one, the summary starts a new thread in the AP channel (a slash command cannot reply in a thread)."""
        with self.lock:
            s, data, results, counts = (self.run_fn(store, as_of) if period is None
                                        else self.run_fn(store, as_of, period=period))
            self.last_summary = slack_blocks.summary(s, results, as_of, len(data["invoices"]), data.get("period"))
            ap = (s.contacts.get("ap_team") or {}).get("slack_user")
            alerts = [channels.alert_text(q, f"<@{ap}>" if ap else None) for q in data.get("quiet_channels", [])]
            log_url = self._store_link("audit_link")
            head = "\n".join([self.last_summary] + alerts
                              + ([f"Every action and decision goes in the <{log_url}|audit log>."] if log_url else []))
            if thread:
                channel, top = thread
                self._post(head + "\nCards follow, one per invoice that needs action.", thread_ts=top,
                           channel=channel)
            else:
                channel, top = self._post(head + "\nCards are in the thread, one per invoice that needs action.")
            if alerts:
                self.last_summary += ". " + " ".join(channels.alert_text(q) for q in data["quiet_channels"])
            links = slack_blocks.invoice_links(data["invoices"], self._inbox()) if getattr(store, "claude", None) else {}
            decided = self._retire_earlier_runs({r.message_id for r in results})
            records = store.document_records(results) if hasattr(store, "document_records") else {}
            try:
                rewrites = store.load_corrections()   # the team's rewrites, learned as wording
            except Exception:  # noqa: BLE001 - without them the agent uses its own wording
                rewrites = []
            for n, r, f in slack_blocks.cards(results):
                key = notes.key(r, f)
                draft = bool(f.draft_note and f.owner and slack_blocks.decidable(r, f))
                link = links.get(r.message_id)
                self.edited.discard(key)   # a fresh draft below, so an earlier edit no longer applies
                earlier = decided.get(key)
                outcome = f"Decided in an earlier run: {earlier}" if earlier else None
                rec = records.get(r.message_id)
                text, blocks = slack_blocks.card(n, r, f, s, key, draft=draft and not earlier, link=link,
                                                 outcome=outcome, records=rec)
                ch, ts = self._post(text, blocks, thread_ts=top, channel=channel)
                self.cards[key] = Card(n, r, f, s, as_of, ch, ts, draft and not earlier, thread_ts=top, link=link,
                                       run=data.get("run_id"), outcome=outcome, records=rec)
                if draft and not earlier:
                    text, own, source = self._first_draft(f, r, s, rewrites)
                    self.drafts[key], self.agent_drafts[key] = text, own
                    self.learned_from[key] = source
                    self.draft_messages[key] = self._post(slack_blocks.draft_reply(f, r, s, text, learned=source),
                                                          thread_ts=top, channel=channel)
            entries = data.get("entries_after", data["entries"])
            posted = {(e["vendor_id"], e["invoice_number"]) for e in entries if e.get("status") == "posted"}
            matched = [r for r in results if r.posting == READY and (r.vendor_id, r.invoice_number) not in posted]
            if not matched:
                self._post("Ready to post: nothing new in this run.", thread_ts=top, channel=channel)
            for start, chunk, part in slack_blocks.parts(matched):
                if not chunk:
                    continue
                chunk_links = {r.message_id: links[r.message_id] for r in chunk if r.message_id in links}
                chunk_records = {r.message_id: records[r.message_id] for r in chunk if r.message_id in records}
                text, blocks = slack_blocks.ready(chunk, s, as_of, {}, start, part, len(matched), chunk_links,
                                                  chunk_records or None)
                _, ts = self._post(text, blocks, thread_ts=top, channel=channel)
                self.ready_msgs[ts] = Ready(chunk, s, as_of, channel, start, part, len(matched), links=chunk_links,
                                            run=data.get("run_id"), records=chunk_records or None)
            self._save_state()
            return top

    SUPERSEDED = "Replaced by a newer run. Please decide in that thread."

    def _retire_earlier_runs(self, emails):
        """Before a new run posts: buttons come off every undecided card and Ready to post row of earlier runs for
        the invoice emails this run covers, so an older thread can never send a note twice or post an invoice that is
        no longer matched. Cards for other emails (another period) keep working. Returns {card key: outcome} for
        cards already decided, which the new run shows without buttons."""
        decided = {}
        for key, card in list(self.cards.items()):
            if card.result.message_id not in emails:
                continue
            del self.cards[key]
            self.draft_messages.pop(key, None)
            if card.outcome:
                decided[key] = card.outcome.replace("Decided in an earlier run: ", "")
                continue
            if not slack_blocks.decidable(card.result, card.finding):
                continue
            try:
                text, blocks = slack_blocks.card(card.n, card.result, card.finding, card.settings, key,
                                                 draft=card.draft, outcome=self.SUPERSEDED,
                                                 link=getattr(card, "link", None), records=getattr(card, "records", None))
                self.client.chat_update(channel=card.channel, ts=card.ts, text=text, blocks=blocks)
            except Exception:  # noqa: BLE001 - a message Slack no longer has: nothing to retire
                pass
        for ts, state in list(self.ready_msgs.items()):
            covered = [r for r in state.results if r.message_id in emails and r.message_id not in state.outcomes]
            for r in covered:
                state.outcomes[r.message_id] = self.SUPERSEDED
            if covered:
                try:
                    self._redraw(ts, state)
                except Exception:  # noqa: BLE001
                    pass
            if all(r.message_id in state.outcomes for r in state.results):
                del self.ready_msgs[ts]
        return decided

    def _ap_refusal(self, user_id, settings, what):
        """The AP team always decides (brief). Only the AP team's or AP lead's Slack user may click a decision.
        Returns the reply for anyone else, or None. With no Slack IDs set at all, anyone may (local tests)."""
        allowed = {str((settings.contacts.get(role) or {}).get("slack_user") or "").strip()
                   for role in ("ap_team", "ap_lead")} - {""}
        if not allowed or user_id in allowed:
            return None
        c = settings.contacts.get("ap_team") or {}
        return f"Only {c.get('name', 'the AP team')}, AP team can decide {what}. This click came from someone else."

    @staticmethod
    def _short(line, r):
        """The outcome line as the brief shows it: "Note sent to Luis in #procurement"."""
        inv = re.escape(r.invoice_number)
        m = re.match(rf"Note sent: {inv} to ([^,]+), .+ in (#\S+)$", line)
        if m:
            return f"Note sent to {m.group(1)} in {m.group(2)}"
        m = re.match(rf"Emailed: {inv} revised invoice requested from (\S+)$", line)
        if m:
            return f"Emailed {r.vendor_name} for a revised invoice ({m.group(1)})"
        return re.sub(rf"^{inv}: ", "", line)

    def run_for_chat(self, as_of, period=None):
        """Chat's run_agent tool. Asked in a channel thread, the whole run goes into that thread, so a second batch
        lands next to the first. Asked in a direct message, it goes to the AP channel."""
        self.run(self.store_factory(), as_of, period, thread=self.reply_to)
        where = "below in this thread" if self.reply_to else f"in {self.channel}, in the run's thread"
        return (f"Done, posted {where}: {self.last_summary}. Each card has its own buttons, and matched invoices are "
                f"in the Ready to post message.")

    @staticmethod
    def _names(f, r, s):
        """The names a draft uses, in a fixed order, so learned wording can swap them."""
        signer = s.contacts["ap_team"]["name"]
        if f.owner == "vendor":
            return [r.vendor_name, signer, s.client_name]
        return [(s.contacts.get(f.owner) or {}).get("name") or "", r.vendor_name, signer]

    def _first_draft(self, f, r, s, rewrites=()):
        """(text, the agent's own draft, (who, invoice) of the rewrite it starts from or None)."""
        own = (vendor_notes.body_text(f, r, s, s.contacts["ap_team"]["name"]) if f.owner == "vendor"
               else notes.draft(f, r, s))
        c = learning.latest_rewrite(rewrites, corrections.mismatch_type(f), "vendor" if f.owner == "vendor" else "person")
        if c and c.get("invoice_number") != r.invoice_number:
            names = self._names(f, r, s)
            learned = learning.apply(learning.template(c["note"], c["draft"], c.get("names") or names), own,
                                     c["draft"], names)
            if learned and not rails.copy_problems(learned):
                return learned, own, (c.get("by") or "the team", c["invoice_number"])
        return own, own, None

    def _execute(self, effects, r, decision, settings, as_of, inbox):
        store = self.store_factory()
        self._note_posts = []

        def post(ch, t):
            self._note_posts.append(self._post(t, channel=ch))
        lines, _ = outcomes.execute(effects, [r], {r.message_id: decision}, store, settings, as_of, post,
                                    google=getattr(store, "g", None) if inbox else None)
        return lines

    def _store_link(self, name, *args):
        """A link from the store to where a step landed, or None (local files, or the link could not be made)."""
        try:
            fn = getattr(self.store_factory(), name, None)
            return fn(*args) if fn else None
        except Exception:  # noqa: BLE001 - a missing link never stops a click
            return None

    def _permalink(self, channel, ts):
        try:
            return self.client.chat_getPermalink(channel=channel, message_ts=ts)["permalink"]
        except Exception:  # noqa: BLE001
            return None

    # ---------- a card's buttons ----------
    def open_reason(self, trigger_id, key):
        """Don't send or Not a problem: ask why first, in one optional line. Returns a message for the clicker or None."""
        card = self.cards.get(key)
        if card is None:
            return "This card is from an earlier run. Type /ap-run for a new one."
        if card.outcome:
            return f"Already decided: {card.outcome}"
        self.client.views_open(trigger_id=trigger_id, view=slack_blocks.reason_box(key, draft=card.draft))
        return None

    def card_click(self, key, choice, user_id, reason=None):
        """A button on one mismatch card. Returns a message for the clicker only, or None.
        reason: why the person didn't take the suggested action, from the reason box."""
        with self.lock, audit.batch(self.store_factory):
            card = self.cards.get(key)
            if card is None:
                return "This card is from an earlier run. Type /ap-run for a new one."
            if card.outcome:
                return f"Already decided: {card.outcome}"
            name = self.name_for(user_id, card.settings)
            refusal = self._ap_refusal(user_id, card.settings, f"card {card.n} ({card.result.invoice_number})")
            if refusal:
                self.log("Decision refused", user_id, settings=card.settings, name=name,
                         invoice=card.result.invoice_number, vendor=card.result.vendor_name,
                         result=corrections.mismatch_type(card.finding), details=refusal + " The card stays open.",
                         run=getattr(card, "run", None))
                return refusal
            decision = {"choice": choice, "by": name, "user": user_id}
            inbox = self._inbox()
            effects = decisions.act(card.result, card.finding, decision, card.settings, inbox=inbox,
                                    drafts=self.drafts)
            lines = self._execute(effects, card.result, decision, card.settings, card.as_of, inbox)
            card.outcome = self._card_outcome(card, choice, name, effects, lines, inbox)
            corrected = self._log_correction(card, key, choice, name, reason)
            if choice == decisions.REJECT:
                card.outcome += slack_blocks.link(corrected, "Corrections row")
            card.outcome += slack_blocks.link(self._store_link("audit_link"), "Audit log")
            self._audit_card(card, key, choice, name, user_id, effects, lines)
            text, blocks = slack_blocks.card(card.n, card.result, card.finding, card.settings, key,
                                             draft=card.draft, outcome=card.outcome, link=getattr(card, "link", None),
                                             records=getattr(card, "records", None))
            self.client.chat_update(channel=card.channel, ts=card.ts, text=text, blocks=blocks)
            self._save_state()
            return None

    def _card_outcome(self, card, choice, name, effects, lines, inbox):
        """What the card says after a click, with a link to where the step landed."""
        r, f = card.result, card.finding
        sent = next((e for e in effects if e.kind == "send_note"), None)
        if choice == decisions.REJECT:
            if card.draft:
                return f"Not sent · {name} will handle it"
            return f"Not a problem, says {name}"
        if sent is not None and sent.channel and self._note_posts:
            short = self._short(lines[0], r) if lines else sent.text
            return (f"✓ Sent by {name} · {short.replace('Note sent to ', 'Note to ')}"
                    + slack_blocks.link(self._permalink(*self._note_posts[-1]), "See the note"))
        if sent is not None and sent.email is not None and lines and lines[0].startswith("Emailed:"):
            query = f'subject:"Revised invoice requested: {r.invoice_number}"'
            return (f"✓ Sent by {name} · Email to {r.vendor_name} for a revised invoice ({sent.to})"
                    + slack_blocks.link(slack_blocks.gmail_search(inbox, query), "See the email"))
        if sent is not None:
            return f"✓ {name} agreed · {lines[0] if lines else sent.text}"
        return f"✓ Flagged by {name} · {f.action}. Nothing was sent"

    def _audit_card(self, card, key, choice, name, user_id, effects, lines):
        """What the person decided on a mismatch card, what the agent then did, and the exact words it sent."""
        f, r = card.finding, card.result
        text = [f"{corrections.mismatch_type(f)}: {f.what}.", f"Suggested action: {f.action}."]
        text += [x if x.endswith(".") else x + "." for x in (lines or [e.text for e in effects if e.text])]
        sent = [e.note for e in effects if e.kind == "send_note" and e.note and choice == decisions.APPROVE]
        if sent:
            text.append(("Words sent, edited by a person: " if key in self.edited else "Words sent: ") + sent[0])
        # Named for the button the person clicked
        if choice == decisions.APPROVE:
            action = ("Agreed with the flag" if not card.draft
                      else "Sent the email" if f.owner == "vendor" else "Sent the note")
        else:
            action = "Didn't send the note" if card.draft else "Marked not a problem"
        audit.record(self.store_factory(), [audit.row(
            action, who=name, slack_id=user_id, invoice=r.invoice_number, vendor=r.vendor_name,
            result=audit.RESULT.get(r.posting, r.posting), details=" ".join(text), run=getattr(card, "run", None))])

    def _log_correction(self, card, key, choice, name, reason=None):
        """A Reject, or an Approve after the note was edited, is a correction (launch plan). Fixed text only.
        The agent proposes a rule change once a mismatch type has 2 corrections, and never changes a rule."""
        if choice == decisions.REJECT:
            did = corrections.REJECTED
        elif key in self.edited:
            did = corrections.EDITED
        else:
            return None
        note = self.drafts.get(key, "") if key in self.edited else ""
        row = corrections.row(card.as_of, card.result, card.finding, did, name, note, reason=reason,
                              draft=self.agent_drafts.get(key, ""), to="vendor" if card.finding.owner == "vendor" else "person")
        n, proposal = corrections.record(self.store_factory(), row)
        where = self._store_link("corrections_link")
        self._post(corrections.logged_text(n, row) + slack_blocks.link(where, "Corrections row"),
                   thread_ts=card.thread_ts, channel=card.channel)
        rows = [audit.row("Logged a correction", invoice=card.result.invoice_number, vendor=card.result.vendor_name,
                          result=row["mismatch_type"], details=f"{did} by {name}. {corrections.logged_text(n, row)}",
                          run=getattr(card, "run", None))]
        if proposal:
            self._post(proposal + slack_blocks.link(self._store_link("settings_link"), "Settings Doc"),
                       thread_ts=card.thread_ts, channel=card.channel)
            rows.append(audit.row("Proposed a rule change", result=row["mismatch_type"], details=proposal,
                                  run=getattr(card, "run", None)))
        audit.record(self.store_factory(), rows)
        return where

    # ---------- Ready to post ----------
    def _redraw(self, ts, state):
        text, blocks = slack_blocks.ready(state.results, state.settings, state.as_of, state.outcomes,
                                          state.start, state.part, state.total, getattr(state, "links", None),
                                          getattr(state, "records", None))
        self.client.chat_update(channel=state.channel, ts=ts, text=text, blocks=blocks)

    def _decide_rows(self, state, rows, choice, user_id):
        """Decide Ready to post rows with one read and one write of Entries, however many rows. Returns the problems
        to show the clicker (a refused or failed row stays open)."""
        name = self.name_for(user_id, state.settings)
        decision = {"choice": choice, "by": name, "user": user_id}

        def logged(r, action, details):
            audit.record(self.store_factory(), [audit.row(
                action, who=name, slack_id=user_id, invoice=r.invoice_number, vendor=r.vendor_name,
                result=audit.RESULT.get(r.posting, r.posting),
                details=f"Total {audit.money(r.total)}. {details}", run=getattr(state, "run", None))])
        problems, effects, going = [], [], []
        for r in rows:
            if choice == decisions.REJECT:
                refusal = self._ap_refusal(user_id, state.settings, r.invoice_number)
                if refusal:
                    logged(r, "Decision refused", refusal + " The row stays open.")
                    problems.append(refusal)
                    continue
            e = decisions.act(r, None, decision, state.settings)
            if e[0].kind == "refused":
                logged(r, "Approval refused", e[0].text + " The row stays open.")
                problems.append(e[0].text)  # the row stays open for the right person
                continue
            effects += e
            going.append(r)
        if not going:
            return problems
        lines, entries_after = outcomes.execute(effects, going, {r.message_id: decision for r in going},
                                                self.store_factory(), state.settings, state.as_of,
                                                lambda ch, t: self._post(t, channel=ch))
        for r in going:
            problem = next((x for x in lines if x.startswith(f"{r.invoice_number} was not posted")), None)
            if problem:
                logged(r, "Posting failed", problem)
                problems.append(problem)
            elif choice == decisions.APPROVE:
                state.outcomes[r.message_id] = (f"✓ Posted to Entries · approved by {name}" + slack_blocks.link(
                    self._store_link("entry_link", entries_after, r.vendor_id, r.invoice_number), "Entries row")
                    + slack_blocks.link(self._store_link("audit_link"), "Audit log"))
                logged(r, "Approved and posted", f"Posted to Entries, approved by {name}.")
            else:
                state.outcomes[r.message_id] = (f"Rejected by {name} · Not posted, {name} will handle it"
                                                + slack_blocks.link(self._store_link(
                                                    "entry_link", entries_after, r.vendor_id, r.invoice_number),
                                                    "Entries row")
                                                + slack_blocks.link(self._store_link("audit_link"), "Audit log"))
                logged(r, "Rejected, not posted", f"Not posted. {name} will handle it.")
        return problems

    def _decide_post(self, state, r, choice, user_id):
        """One row. Returns a problem to show the clicker, or None when decided."""
        problems = self._decide_rows(state, [r], choice, user_id)
        return problems[0] if problems else None

    def post_click(self, ts, message_id, choice, user_id):
        with self.lock:
            state = self.ready_msgs.get(ts)
            if state is None:
                return "This message is from an earlier run. Type /ap-run for a new one."
            if message_id in state.outcomes:
                return f"Already decided: {state.outcomes[message_id]}"
            r = next(x for x in state.results if x.message_id == message_id)
            problem = self._decide_post(state, r, choice, user_id)
            self._redraw(ts, state)
            self._save_state()
            return problem

    # ---------- draft editor ----------
    def open_editor(self, trigger_id, key):
        card = self.cards.get(key)
        if key not in self.draft_messages or card is None:
            return "This draft is from an earlier run. Type /ap-run for a new one."
        if card.outcome:
            return f"Already decided: {card.outcome}"
        self.client.views_open(trigger_id=trigger_id, view=slack_blocks.draft_editor(key, self.drafts[key]))
        return None

    def draft_problem(self, key, text):
        """Checked before Slack's 3 seconds run out: copy rules, a card from an earlier run, a decided card."""
        problems = rails.copy_problems(text)
        if problems:
            return "Please fix: " + ", ".join(problems)
        card = self.cards.get(key)
        if key not in self.draft_messages or card is None:
            return "This draft is from an earlier run."
        if card.outcome:
            return f"Already decided: {card.outcome}"
        return None

    def save_draft(self, key, text, user_id=None):
        """Returns an error to show in the editor, or None when saved."""
        problem = self.draft_problem(key, text)
        if problem:
            return problem
        card = self.cards.get(key)
        before = self.drafts.get(key, "")
        self.drafts[key] = text.strip()
        self.edited.add(key)
        self._save_state()
        self.log("Edited the draft note", user_id, settings=card.settings, invoice=card.result.invoice_number,
                 vendor=card.result.vendor_name, result=corrections.mismatch_type(card.finding),
                 details=f"Before: {before} After: {self.drafts[key]}", run=getattr(card, "run", None))
        ch, ts = self.draft_messages[key]
        self.client.chat_update(channel=ch, ts=ts, text=slack_blocks.draft_reply(
            card.finding, card.result, card.settings, self.drafts[key], edited=True,
            learned=getattr(self, "learned_from", {}).get(key)))
        return None
