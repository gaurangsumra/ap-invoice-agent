"""Chat with the AP Agent in plain English (agreed Dec 12).

Claude understands the message and picks from a fixed list of tools. Code does the work and all the math.
What chat can do: run the agent (or rerun as of a date), answer questions about invoices, show what a rule change
would do without saving it, add a dummy invoice, and reset after a confirm button.
What chat cannot do: approve, post or send (only the buttons in a run's thread, by the named approver), or change a rule
(only the Settings Doc). There is no tool for those, so the model cannot do them even if asked.
"""
import dataclasses
import json
import re
from datetime import date

from . import new_invoice, rails, runlog, settings as settings_mod, usage
from .cards import card_lines, person
from .match import DUPLICATE, HELD, READY, REPLACED, WAITING, Matcher, _norm, usd

MODEL = "claude-opus-5-5"
DEMO_TODAY = "2026-12-11"   # the demo's "today", a Friday
MAX_STEPS = 6               # tool calls per message, so a confused model cannot loop
HISTORY = 20                # messages kept per conversation

RESULT_WORDS = {READY: "matched, ready for approval", WAITING: "waiting for a receipt", HELD: "held, mismatch",
                DUPLICATE: "held, duplicate", REPLACED: "replaced by a revised copy"}
RULES = {"price_tolerance_pct": "Price tolerance (%)", "quantity_tolerance_pct": "Quantity tolerance (%)",
         "receipt_wait_working_days": "Wait before flagging a missing receipt (working days)",
         "approval_limit_usd": "AP team approves up to (USD), AP lead above"}

SYSTEM = f"""You are the AP Agent for {{client}}, a prototype that processes supplier invoices with a three-way match
(invoice vs purchase order vs goods receipt). You talk with the AP team in Slack.

Today in the demo is Friday {DEMO_TODAY}. Turn words like "Monday" or "next Wednesday" into a YYYY-MM-DD date
from that day. All data is dummy data.

Use the tools for every fact and every number. Never work out an amount, a percentage or a match result yourself.
If a tool did not give you a fact, say you do not know.

You cannot approve, post or send anything. That happens only with the buttons in a run's thread: on a mismatch card,
"Send to <name>" or "Send email" sends the drafted note, "Don't send" leaves it with the AP team, "Agree, flag it" and
"Not a problem" answer a flag. On the Ready to post message, Approve posts an invoice to Entries, by the person named
as approver. If asked to
approve, post or send, say so and point to those buttons. You cannot change a rule either. Rules live in the Settings Doc ({{doc}}). If asked to change one, offer
to show what the change would do with what_if, and say the Settings Doc is where to change it.

Reset undoes every live change. Only call reset when the person clearly asks to start over.

Refer to people by name or role (Luis, procurement), never as he or she.

Write short Slack messages: a sentence or two, or a few bullets. Name invoices by number. Use Slack bold (*text*)
sparingly. American spelling. No em dashes, no semicolons. Say "mismatch", never "exception".

Sound like someone on the AP team who knows the books. Lead with the answer, then the fact behind it. Plain operating
words ("Luis needs to confirm the price on TH-4422"), contractions, exact numbers. Vary sentence length. Do not write
"not X, it's Y" contrasts, a closing line that repeats the answer, offers like "let me know if", or praise of the
question. Do not use these words: delve, leverage, seamless, robust, streamline, navigate, dynamic, landscape,
moreover, furthermore."""

TOOLS = [
    {"name": "run_agent",
     "description": "Run the AP Agent now: read the inbox, match every invoice, write entries, and post the summary, "
                    "one card per mismatch with its own buttons, and the Ready to post message to the AP channel. Use when asked to run, "
                    "process, check or rerun invoices.",
     "input_schema": {"type": "object", "properties": {
         "as_of": {"type": "string", "description": "Run date YYYY-MM-DD. Omit for today in the demo."},
         "period": {"type": "string", "enum": ["recent", "older", "all"],
                    "description": "recent: invoices received in the last 7 days (\"last week's invoices\"). older: "
                                   "received before that (\"beyond last week\"). all: every invoice. Default all."}}}},
    {"name": "lookup",
     "description": "Facts about invoices from a fresh match that changes nothing: invoice date, date received, "
                    "line items, total, PO, result, approver, whether it is posted in Entries, and each mismatch "
                    "with why, suggested action and owner. Also the earliest and latest invoice and received dates. Filter by invoice number, result or "
                    "owner, or leave all empty for every invoice.",
     "input_schema": {"type": "object", "properties": {
         "invoice_number": {"type": "string"},
         "result": {"type": "string", "enum": ["matched", "mismatch", "waiting", "duplicate", "replaced", "all"]},
         "owner": {"type": "string", "enum": ["ap_team", "ap_lead", "procurement", "warehouse", "vendor"]},
         "as_of": {"type": "string", "description": "YYYY-MM-DD. Omit for today in the demo."}}}},
    {"name": "settings",
     "description": "The current settings from the Settings Doc: rules, contacts and who owns each mismatch.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "what_if",
     "description": "Show which invoices would change result if one rule had another value. Nothing is saved.",
     "input_schema": {"type": "object", "required": ["rule", "value"], "properties": {
         "rule": {"type": "string", "enum": list(RULES)},
         "value": {"type": "string", "description": "The new value, such as 5 or 10000"},
         "as_of": {"type": "string"}}}},
    {"name": "add_invoice",
     "description": "Put a new dummy vendor invoice in the test inbox. Anything not named is copied from the "
                    "vendor's latest open PO. Vendors: Quillfeather, Marrowstone, Tindlewood, Fernhollow, "
                    "Brackwater, Lumenford, Pebblecrest. It is processed on the next run.",
     "input_schema": {"type": "object", "required": ["vendor"], "properties": {
         "vendor": {"type": "string"}, "qty": {"type": "string"}, "price": {"type": "string"},
         "po": {"type": "string"}, "no_po": {"type": "boolean"}, "item": {"type": "string"},
         "number": {"type": "string"},
         "blank": {"type": "array", "items": {"type": "string", "enum": ["date", "total", "currency", "number"]}},
         "as_of": {"type": "string"}}}},
    {"name": "reset",
     "description": "Ask to put all the starting data back, undoing every live change. A confirm button is shown "
                    "first, nothing happens until it is clicked.",
     "input_schema": {"type": "object", "properties": {}}},
]


def tidy(text):
    """Keep the model's words inside the copy rules, whatever it wrote."""
    text = text.replace(" — ", ", ").replace("—", ", ").replace("–", "-").replace(";", ".")
    text = re.sub(r"\bexceptions\b", "mismatches", text)
    text = re.sub(r"\bexception\b", "mismatch", text)
    text = re.sub(r"\bExceptions\b", "Mismatches", text)
    return re.sub(r"\bException\b", "Mismatch", text)


def _as_of(value):
    if not value:
        return DEMO_TODAY
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise ValueError(f'"{value}" is not a date. Use YYYY-MM-DD') from None


def describe(r, s, inv=None, entry=None):
    """One invoice as plain facts for the model: what the invoice says, when it came, what the match found,
    and where it stands in Entries."""
    inv = inv or {}
    out = {"invoice": r.invoice_number, "vendor": r.vendor_name, "po": r.proposed_po or r.po_number,
           "invoice_date": inv.get("invoice_date") or "not on the invoice",
           "received": (r.received_at or "")[:10] or None,
           "total": usd(r.total), "result": RESULT_WORDS.get(r.posting, r.posting)}
    if inv.get("lines"):
        out["lines"] = [{"item": ln.get("sku"), "description": ln.get("description"), "qty": ln.get("qty"),
                         "unit": ln.get("unit"), "unit_price": usd(ln["unit_price"]) if ln.get("unit_price") else None,
                         "amount": usd(ln["amount"]) if ln.get("amount") else None} for ln in inv["lines"]]
    out["in_entries"] = ({"status": entry.get("status"), "posted_on": entry.get("posted_on"),
                          "posted_by": entry.get("posted_by")} if entry else {"status": "not entered yet"})
    if r.posting == READY:
        out["approver"] = person(r.approver, r, s)
    out["mismatches"] = [{"check": f.check_name, "what": f.what, "why": f.why,
                          "suggested_action": card_lines(f, r, s)[2]} for f in r.mismatches]
    notes = [f.what for f in r.notes]
    if notes:
        out["notes"] = notes
    return out


class Chat:
    def __init__(self, claude, store_factory, run_agent, doc_link="the Settings Doc", secrets=()):
        self.claude = claude
        self.store_factory = store_factory
        self.run_agent = run_agent           # run_agent(as_of) posts a full run and returns a short summary
        self.doc_link = doc_link
        self.secrets = [s for s in secrets if s]
        self.history = {}                    # conversation key -> messages
        self.pending_reset = set()           # conversations with a reset button showing
        self.log = None                      # agent.log, set by slack_app: adds a row to the audit log

    # ---------- tools ----------
    def _snapshot(self, as_of, rules=None):
        store = self.store_factory()
        s = store.load_settings()
        if rules:
            s = dataclasses.replace(s, rules=dataclasses.replace(s.rules, **rules))
        d = store.load(as_of)
        entries = store.load_entries()
        results = Matcher(s, d["vendors"], d["pos"], d["receipts"], entries, as_of).match_all(d["invoices"])
        self._invoices = {i.get("message_id"): i for i in d["invoices"]}
        self._entries = {(e["vendor_id"], _norm(e["invoice_number"])): e for e in entries}
        return s, results

    def tool(self, name, args, conversation):
        """Run one tool. Returns (text for the model, extra Slack blocks or None)."""
        if name == "run_agent":
            period = args.get("period") if args.get("period") in ("recent", "older") else None
            as_of = _as_of(args.get("as_of"))
            return (self.run_agent(as_of, period) if period else self.run_agent(as_of)), None
        if name == "lookup":
            s, results = self._snapshot(_as_of(args.get("as_of")))
            want = args.get("result") or "all"
            kinds = {"matched": {READY}, "mismatch": {HELD, DUPLICATE}, "waiting": {WAITING},
                     "duplicate": {DUPLICATE}, "replaced": {REPLACED}}.get(want)
            number = _norm(args.get("invoice_number"))
            picked = [r for r in results
                      if (not number or _norm(r.invoice_number) == number)
                      and (kinds is None or r.posting in kinds)
                      and (not args.get("owner") or any(f.owner == args["owner"] for f in r.mismatches))]
            invs = [self._invoices.get(r.message_id) or {} for r in picked]
            dated = sorted(i["invoice_date"] for i in invs if i.get("invoice_date"))
            came = sorted((r.received_at or "")[:10] for r in picked if r.received_at)
            return json.dumps({
                "as_of": _as_of(args.get("as_of")), "count": len(picked),
                "dates": {"invoice_date_earliest": dated[0] if dated else None,
                          "invoice_date_latest": dated[-1] if dated else None,
                          "received_earliest": came[0] if came else None, "received_latest": came[-1] if came else None,
                          "no_invoice_date": [r.invoice_number for r, i in zip(picked, invs) if not i.get("invoice_date")]},
                "invoices": [describe(r, s, inv, self._entries.get((r.vendor_id, _norm(r.invoice_number))))
                             for r, inv in zip(picked, invs)]}), None
        if name == "settings":
            s = self.store_factory().load_settings()
            return json.dumps({
                "rules": {RULES[k]: (settings_mod.limit_text(getattr(s.rules, k)) if k == "approval_limit_usd"
                                     else str(getattr(s.rules, k))) for k in RULES},
                "contacts": {c.get("role", k): {"name": c.get("name"), "channel": c.get("channel")}
                             for k, c in s.contacts.items()},
                "owners": {label: settings_mod.ROLE_LABELS[s.owners[codes[0]]]
                           for _, label, codes in settings_mod.MISMATCH_TYPES},
                "settings_doc": self.doc_link}), None
        if name == "what_if":
            rule = args["rule"]
            value = settings_mod._number(args["value"], RULES[rule])
            if rule == "receipt_wait_working_days":
                value = int(value)
            as_of = _as_of(args.get("as_of"))
            s0, before = self._snapshot(as_of)
            _, after = self._snapshot(as_of, {rule: value})
            changed = [{"invoice": a.invoice_number, "before": RESULT_WORDS[a.posting], "after": RESULT_WORDS[b.posting],
                        "before_approver": person(a.approver, a, s0) if a.posting == READY else None,
                        "after_approver": person(b.approver, b, s0) if b.posting == READY else None}
                       for a, b in zip(before, after)
                       if (a.posting, a.codes, a.approver) != (b.posting, b.codes, b.approver)]
            now = getattr(s0.rules, rule)
            now = settings_mod.limit_text(now) if rule == "approval_limit_usd" else str(now)
            return json.dumps({"rule": RULES[rule], "now": now, "would_be": str(value),
                               "saved": False, "changed": changed,
                               "matched_now": sum(r.posting == READY for r in before),
                               "matched_would_be": sum(r.posting == READY for r in after)}), None
        if name == "add_invoice":
            store = self.store_factory()
            s = store.load_settings()
            as_of = _as_of(args.get("as_of"))
            kw = {k: args[k] for k in ("qty", "price", "po", "no_po", "item", "number", "blank") if args.get(k)}
            inv = new_invoice.make(store.load(as_of), s.client_name, as_of, args["vendor"], **kw)
            store.add_invoice(inv)
            if self.log:
                self.log("Added a dummy invoice", invoice=inv.get("invoice_number"), vendor=inv.get("vendor_name"),
                         details=f"Asked for in chat. {new_invoice.describe(inv)}.")
            return new_invoice.describe(inv) + ". It is processed on the next run.", None
        if name == "reset":
            self.pending_reset.add(conversation)
            blocks = [{"type": "actions", "elements": [
                {"type": "button", "action_id": "reset_confirm", "style": "danger", "value": conversation,
                 "text": {"type": "plain_text", "text": "Yes, reset everything"}},
                {"type": "button", "action_id": "reset_cancel", "value": conversation,
                 "text": {"type": "plain_text", "text": "Cancel"}}]}]
            return "A confirm button is now showing. Nothing has been reset yet.", blocks
        raise ValueError(f"No tool called {name}")

    def confirm_reset(self, conversation):
        if conversation not in self.pending_reset:
            return "That reset button is from an earlier message. Ask me again to reset."
        self.pending_reset.discard(conversation)
        self.store_factory().reset()
        return "Done. The starting data is back, and every live change and added invoice is undone."

    # ---------- one message ----------
    def reply(self, conversation, text, settings_client="Halbrook"):
        """Answer one message. Returns (text, blocks). Never raises: a failure becomes a plain message.
        What the answer cost goes in the run log as a chat row. A run started from chat logs its own row."""
        with usage.meter() as m:
            out = self._reply(conversation, text, settings_client)
        if m.calls:
            try:
                runlog.append(self.store_factory(), runlog.chat_row(m))
            except Exception:  # noqa: BLE001 - the dashboard missing a row never stops an answer
                pass
        return out

    def _reply(self, conversation, text, settings_client):
        messages = self.history.setdefault(conversation, [])
        start = len(messages)
        messages.append({"role": "user", "content": text})
        extra_blocks = None
        try:
            for _ in range(MAX_STEPS):
                response = self.claude.messages.create(
                    model=MODEL, max_tokens=4000, output_config={"effort": "low"},
                    system=SYSTEM.replace("{client}", settings_client).replace("{doc}", self.doc_link),
                    tools=TOOLS, messages=messages)
                usage.add("chat", response, MODEL)
                messages.append({"role": "assistant", "content": response.content})
                uses = [b for b in response.content if b.type == "tool_use"]
                if response.stop_reason != "tool_use" or not uses:
                    answer = " ".join(b.text for b in response.content if b.type == "text").strip()
                    if response.stop_reason == "refusal" or not answer:
                        answer = "I can't help with that one. Try asking about an invoice, or ask me to run the agent."
                    break
                results = []
                for u in uses:
                    try:
                        out, blocks = self.tool(u.name, u.input, conversation)
                        extra_blocks = blocks or extra_blocks
                        results.append({"type": "tool_result", "tool_use_id": u.id, "content": out})
                    except Exception as e:  # noqa: BLE001 - the model sees the problem and can explain it
                        results.append({"type": "tool_result", "tool_use_id": u.id, "is_error": True,
                                        "content": rails.redact(f"Error: {e}", self.secrets)})
                messages.append({"role": "user", "content": results})
            else:
                answer = "That took too many steps, so I stopped. Could you ask it a simpler way?"
                messages.append({"role": "assistant", "content": answer})
        except Exception as e:  # noqa: BLE001
            del messages[start:]  # drop this exchange so the conversation stays valid
            return rails.redact(f"Sorry, I hit a problem: {e}", self.secrets), None
        self._trim(conversation)
        return tidy(answer), extra_blocks

    def _trim(self, conversation):
        """Keep the last HISTORY messages, starting at a plain user question so tool turns stay paired."""
        msgs = self.history[conversation]
        if len(msgs) <= HISTORY:
            return
        cut = len(msgs) - HISTORY
        while cut < len(msgs) and not (msgs[cut]["role"] == "user" and isinstance(msgs[cut]["content"], str)):
            cut += 1
        self.history[conversation] = msgs[cut:]
