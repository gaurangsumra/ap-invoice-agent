"""Step 4: the whole Slack flow with a stand-in Slack client that records every message, edit and pop-up.
Each mismatch card has its own Approve, Reject and Edit draft. Matched invoices sit in one Ready to post message
with a button per invoice and Approve all. A click acts at once (agreed Dec 12).
No Slack, no network. Runs on local files, and once on the stand-in Gmail for the vendor email."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import rails, slack_blocks  # noqa: E402
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import GoogleStore, LocalStore  # noqa: E402
import run as run_mod  # noqa: E402
from tests.test_inbox import FakeClaude, FakeGmail  # noqa: E402

MAYA = "U0DEMOMAYA"


class FakeSlack:
    def __init__(self):
        self.posts, self.updates, self.views, self.n = [], [], [], 0
        self.messages = {}

    def chat_postMessage(self, channel, text, blocks=None, thread_ts=None, **kw):
        self.kw = kw
        self.n += 1
        ts = f"{self.n}.000"
        ch = "C_" + channel.lstrip("#")
        self.posts.append(SimpleNamespace(channel=ch, text=text, blocks=blocks, thread_ts=thread_ts, ts=ts))
        self.messages[ts] = self.posts[-1]
        return {"channel": ch, "ts": ts}

    def chat_update(self, channel, ts, text, blocks=None):
        self.updates.append(SimpleNamespace(channel=channel, ts=ts, text=text, blocks=blocks))
        self.messages[ts].text, self.messages[ts].blocks = text, blocks

    def chat_getPermalink(self, channel, message_ts):
        return {"permalink": f"https://slack.example/archives/{channel}/p{message_ts.replace('.', '')}"}

    def views_open(self, trigger_id, view):
        self.views.append(view)

    def users_info(self, user):
        return {"user": {"real_name": "Someone Else"}}

    def in_channel(self, name):
        return [p for p in self.posts if p.channel == "C_" + name]


def all_text(slack):
    """Every piece of text a reviewer could see."""
    out = []
    for m in list(slack.messages.values()) + slack.updates:
        out.append(m.text)
        for b in m.blocks or []:
            if "text" in b:
                out.append(b["text"]["text"])
            for el in b.get("elements", []):
                out.append(el["text"]["text"] if isinstance(el.get("text"), dict) else el.get("text", ""))
    return out


def approve_each(agent, ts, user):
    """Click Approve on every open row of one Ready to post message, one by one. Returns the problems or None."""
    state = agent.ready_msgs.get(ts)
    if state is None:
        return "This message is from an earlier run."
    problems = [p for r in list(state.results) if r.message_id not in state.outcomes
                for p in [agent.post_click(ts, r.message_id, "approve", user)] if p]
    return " ".join(problems) or None


def buttons(msg):
    return [el for b in msg.blocks or [] if b["type"] == "actions" for el in b["elements"]]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.slack = FakeSlack()
        self.store = LocalStore(folder=self.tmp.name)
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run,
                                secrets=["xoxb-secret-value-123"])

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, text=""):
        self.assertIsNone(self.agent.command(text))

    def card_for(self, number):
        return next(c for k, c in self.agent.cards.items() if c.result.invoice_number == number)

    def key_for(self, number):
        return next(k for k, c in self.agent.cards.items() if c.result.invoice_number == number)

    def ready_msg(self):
        [(ts, state)] = list(self.agent.ready_msgs.items())
        return ts, state

    def mid(self, number):
        _, state = self.ready_msg()
        return next(r.message_id for r in state.results if r.invoice_number == number)

    def posted(self):
        return {e["invoice_number"] for e in self.store.load_entries() if e["status"] == "posted"} - {"PG-3290", "QF-2240"}


class Layout(Base):
    def test_summary_then_cards_and_drafts_in_its_thread_then_ready_to_post(self):
        self.start()
        top = self.slack.posts[0]
        self.assertEqual(top.text.split("\n")[0], "Halbrook AP run · Run date: Fri, Dec 11 · Scope: every invoice "
                                                  "received by Dec 11 · 20 invoices: 10 matched, 10 with mismatches")
        self.assertIsNone(top.thread_ts)
        self.assertTrue(all(p.thread_ts == top.ts for p in self.slack.posts[1:]))
        self.assertEqual(len(self.agent.cards), 11)
        self.assertTrue(self.slack.posts[-1].text.startswith("*Ready to post (10)*"))

    def test_a_card_has_its_own_buttons_and_reads_cleanly(self):
        self.start()
        card = self.slack.messages[self.card_for("TH-4422").ts]
        self.assertEqual(card.text.split("\n"), [
            "*9 · TH-4422 · Tindlewood Hydraulics*",   # cards follow arrival, the older batch first
            "Check: Price and currency (invoice vs PO)",          # the launch plan's check name, word for word
            "Price $412.00 vs PO $396.00, $192.00 over",          # the amount is not repeated
            "4.0% above the PO, outside the 2% tolerance.",
            "Suggested action: Ask owner which currency or price is correct · Owner: Luis, Procurement"])
        self.assertEqual([b["text"]["text"] for b in buttons(card)], ["Send to Luis", "Edit draft", "Don't send"])

    def test_a_card_without_dollars_in_its_line_shows_the_amount_once(self):
        self.start()
        card = self.slack.messages[self.card_for("QF-2311").ts]
        self.assertEqual(card.text.split("\n")[1:3], ["Check: PO and receipt usable and match", "PO-10395 is closed · Invoice total $580.00"])

    def test_a_flag_only_card_has_approve_and_reject_but_no_draft(self):
        self.start()
        card = self.slack.messages[self.card_for("PG-3290").ts]
        self.assertEqual([b["text"]["text"] for b in buttons(card)], ["Agree, flag it", "Not a problem"])

    def test_a_waiting_card_has_no_buttons_and_says_why(self):
        self.start("as of Dec 4")   # LE-0931 arrived Dec 3: within its 3 working days
        card = self.slack.messages[self.card_for("LE-0931").ts]
        self.assertEqual(buttons(card), [])
        self.assertIn("rechecks daily", card.blocks[-1]["elements"][0]["text"])

    def test_each_draft_sits_right_under_its_card(self):
        self.start()
        posts = self.slack.posts
        i = next(i for i, p in enumerate(posts) if p.ts == self.card_for("TH-4422").ts)
        self.assertTrue(posts[i + 1].text.startswith("*Draft to Luis, Procurement in #procurement:*"))
        self.assertNotIn("($192.00)", posts[i + 1].text)
        fp = posts[next(i for i, p in enumerate(posts) if p.ts == self.card_for("FP-5534").ts) + 1].text
        self.assertNotIn("($1,260.00)", fp)
        self.assertIn("There's no PO number on the invoice. Likely PO: PO-10410, the only open Fernhollow Packaging PO with these items. Can you confirm PO-10410 is the right PO? Thanks!", fp)

    def test_ready_to_post_has_a_row_per_invoice_and_no_approve_all(self):
        self.start()
        ts, _ = self.ready_msg()
        msg = self.slack.messages[ts]
        rows = [b for b in msg.blocks if b.get("block_id", "").startswith("row_")]
        self.assertEqual(len(rows), 10)
        self.assertEqual(len(buttons(msg)), 20)   # Approve and Reject per invoice, nothing else
        self.assertNotIn("Approve all", str(msg.blocks))
        line = next(b["text"]["text"] for b in msg.blocks if "TH-4410" in b.get("text", {}).get("text", ""))
        self.assertIn("$40.00 below the PO, inside tolerance · Approver: <@U0DEMOMAYA>, AP team", line)

    def test_every_text_follows_the_copy_rules_before_and_after_clicks(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        self.agent.card_click(self.key_for("QF-2311"), "reject", MAYA)
        ts, _ = self.ready_msg()
        approve_each(self.agent, ts, MAYA)
        rails.check_copy(all_text(self.slack))

    def test_messages_fit_slack_limits(self):
        self.start()
        for m in self.slack.posts:
            self.assertLessEqual(len(m.blocks or []), 50)
            for b in m.blocks or []:
                if "text" in b:
                    self.assertLessEqual(len(b["text"]["text"]), 3000)
                for el in b.get("elements", []):
                    if el.get("type") == "button":
                        self.assertLessEqual(len(el["value"]), 2000)

    def test_a_long_ready_list_splits(self):
        got = slack_blocks.parts(list(range(45)))
        self.assertEqual([(s, len(c), p) for s, c, p in got], [(0, 20, (1, 3)), (20, 20, (2, 3)), (40, 5, (3, 3))])


class Mentions(Base):
    def with_slack_ids(self):
        import dataclasses
        s = self.store.load_settings()
        contacts = {**s.contacts, "procurement": {**s.contacts["procurement"], "slack_user": "U0DANA"}}
        s2 = dataclasses.replace(s, contacts=contacts)
        self.store.load_settings = lambda: s2

    def test_an_owner_with_a_slack_account_is_a_real_mention_and_the_note_notifies_them(self):
        self.with_slack_ids()
        self.start()
        card = self.slack.messages[self.card_for("TH-4422").ts]
        self.assertTrue(card.text.endswith("· Owner: <@U0DANA>, Procurement"))
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        [note] = self.slack.in_channel("procurement")
        self.assertTrue(note.text.startswith("*Invoice TH-4422* · <@U0DANA>\nHi Luis"))

    def test_the_draft_reply_does_not_ping_anyone_before_approval(self):
        self.with_slack_ids()
        self.start()
        drafts = [p.text for p in self.slack.posts if p.text.startswith("*Draft")]
        self.assertFalse(any("<@" in d for d in drafts))

    def test_an_owner_without_a_slack_account_keeps_their_name(self):
        self.start()
        card = self.slack.messages[self.card_for("TH-4422").ts]
        self.assertTrue(card.text.endswith("· Owner: Luis, Procurement"))


class Restart(Base):
    def test_buttons_keep_working_after_the_agent_restarts(self):
        state = Path(self.tmp.name) / "slack_state.pkl"
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run, state_path=state)
        self.start()
        key = self.key_for("TH-4422")
        self.agent.save_draft(key, "Hi Luis, please check the price. Maya")
        ts, _ = self.ready_msg()
        mid = self.mid("QF-2291")
        again = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run, state_path=state)
        self.assertIsNone(again.card_click(key, "approve", MAYA))
        self.assertIn("please check the price", self.slack.in_channel("procurement")[0].text)
        self.assertIsNone(again.post_click(ts, mid, "approve", MAYA))
        third = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run, state_path=state)
        self.assertTrue(third.card_click(key, "reject", MAYA).startswith("Already decided"))

    def test_a_broken_state_file_is_ignored(self):
        state = Path(self.tmp.name) / "slack_state.pkl"
        state.write_bytes(b"not a pickle")
        agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run, state_path=state)
        self.assertEqual(agent.cards, {})


class CardClicks(Base):
    def test_approve_sends_the_note_and_the_card_says_so(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "approve", MAYA)
        [note] = self.slack.in_channel("procurement")
        self.assertTrue(note.text.startswith("*Invoice TH-4422*\nHi Luis"))
        card = self.slack.messages[self.card_for("TH-4422").ts]
        self.assertEqual(buttons(card), [])
        outcome = card.blocks[-1]["elements"][0]["text"]
        self.assertTrue(outcome.startswith("✓ Sent by Maya · Note to Luis in #procurement · <https://slack.example/"))
        self.assertTrue(outcome.endswith(f"/p{note.ts.replace('.', '')}|See the note>"))   # the note itself

    def test_reject_sends_nothing_and_says_who_handles_it(self):
        self.start()
        self.agent.card_click(self.key_for("TH-4422"), "reject", MAYA)
        self.assertEqual(self.slack.in_channel("procurement"), [])
        card = self.slack.messages[self.card_for("TH-4422").ts]
        self.assertEqual(card.blocks[-1]["elements"][0]["text"], "Not sent · Maya will handle it")

    def test_approve_on_a_flag_only_card_is_logged_as_agreed(self):
        self.start()
        self.agent.card_click(self.key_for("PG-3290"), "approve", MAYA)
        card = self.slack.messages[self.card_for("PG-3290").ts]
        self.assertIn("✓ Flagged by Maya · Flag the invoice. Nothing was sent", card.blocks[-1]["elements"][0]["text"])

    def test_a_second_click_does_nothing(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.card_click(key, "approve", MAYA)
        self.assertTrue(self.agent.card_click(key, "reject", MAYA).startswith("Already decided"))
        self.assertEqual(len(self.slack.in_channel("procurement")), 1)

    def test_two_cards_on_one_invoice_are_decided_separately(self):
        self.start()
        th = [k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4430"]
        self.assertEqual(len(th), 2)
        price = next(k for k in th if k.endswith("PRICE_ABOVE"))
        self.agent.card_click(price, "approve", MAYA)
        self.assertIsNone(next(c for k, c in self.agent.cards.items() if k in th and k != price).outcome)

    def test_a_card_from_before_a_reset_says_so(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.command("reset")
        self.assertIn("earlier run", self.agent.card_click(key, "approve", MAYA))


class PostClicks(Base):
    def test_approve_posts_that_invoice_and_the_row_says_so(self):
        self.start()
        ts, _ = self.ready_msg()
        self.assertIsNone(self.agent.post_click(ts, self.mid("QF-2291"), "approve", MAYA))
        self.assertEqual(self.posted(), {"QF-2291"})
        msg = self.slack.messages[ts]
        self.assertIn("✓ Posted to Entries · approved by Maya", str(msg.blocks))
        self.assertEqual(len(buttons(msg)), 18)

    def test_approving_each_row_posts_every_open_row_once(self):
        self.start()
        ts, _ = self.ready_msg()
        self.agent.post_click(ts, self.mid("QF-2291"), "reject", MAYA)
        self.assertIsNone(approve_each(self.agent, ts, MAYA))
        self.assertEqual(len(self.posted()), 9)
        self.assertNotIn("QF-2291", self.posted())
        self.assertEqual(buttons(self.slack.messages[ts]), [])

    def test_someone_who_is_not_the_approver_is_told_and_the_row_stays_open(self):
        self.start()
        ts, state = self.ready_msg()
        msg = self.agent.post_click(ts, self.mid("QF-2291"), "approve", "U0STRANGER")
        self.assertIn("Only Maya, AP team can approve QF-2291", msg)
        self.assertEqual(self.posted(), set())
        self.assertNotIn(self.mid("QF-2291"), state.outcomes)
        self.assertIn("Only Maya", approve_each(self.agent, ts, "U0STRANGER"))
        self.assertEqual(self.posted(), set())

    def test_a_posted_invoice_is_not_offered_again_on_the_next_run(self):
        self.start()
        ts, _ = self.ready_msg()
        self.agent.post_click(ts, self.mid("QF-2291"), "approve", MAYA)
        self.agent.forget()
        self.start()
        _, state = self.ready_msg()
        self.assertNotIn("QF-2291", [r.invoice_number for r in state.results])
        self.assertTrue(self.slack.messages[_].text.startswith("*Ready to post (9)*"))


class Drafts(Base):
    def test_edit_opens_with_the_draft_and_the_edit_is_what_gets_sent(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.open_editor("trigger-1", key)
        view = self.slack.views[0]
        self.assertTrue(view["blocks"][0]["element"]["initial_value"].startswith("Hi Luis"))
        self.assertLessEqual(len(view["title"]["text"]), 24)
        self.assertIsNotNone(self.agent.save_draft(key, "Hi Luis; quick one"))  # semicolon refused
        self.assertIsNone(self.agent.save_draft(key, "Hi Luis, please call Tindlewood about the price. Thanks, Maya"))
        self.assertTrue(self.slack.updates[-1].text.endswith("_Edited_"))
        self.agent.card_click(key, "approve", MAYA)
        [note] = self.slack.in_channel("procurement")
        self.assertIn("please call Tindlewood about the price", note.text)

    def test_no_editing_after_the_card_is_decided(self):
        self.start()
        key = self.key_for("TH-4422")
        self.agent.card_click(key, "approve", MAYA)
        self.assertTrue(self.agent.open_editor("t", key).startswith("Already decided"))


class Commands(Base):
    def test_help_reset_and_new_invoice_reply_to_the_person(self):
        self.assertIn("/ap-run as of Dec 16", self.agent.command("help"))
        self.assertIn("Did not understand", self.agent.command("dance"))
        self.assertIn("Starting data put back", self.agent.command("reset"))
        reply = self.agent.command("new invoice lumenford qty 200")
        self.assertTrue(reply.startswith("Added LE-0945 from Lumenford Electrical"))
        self.assertTrue(self.agent.command("new invoice bob").startswith("Stopped: No dummy vendor"))

    def test_as_of_dec_16_flags_the_waits_and_they_get_buttons(self):
        self.start("as of Dec 16")
        self.assertIn("Run date: Wed, Dec 16", self.slack.posts[0].text)
        card = self.slack.messages[self.card_for("BS-1195").ts]
        self.assertEqual([b["text"]["text"] for b in buttons(card)], ["Send to Luis", "Edit draft", "Don't send"])

    def test_a_stopped_run_never_shows_a_key(self):
        def boom(store, as_of):
            raise rails.RailError("bad token xoxb-secret-value-123 here")
        self.agent.run_fn = boom
        reply = self.agent.command("")
        self.assertTrue(reply.startswith("Stopped:"))
        self.assertNotIn("xoxb-secret-value-123", reply)

    def test_chat_runs_post_the_same_thing_and_say_where(self):
        reply = self.agent.run_for_chat("2026-12-11")
        self.assertIn("Done, posted in #ap-agent, in the run's thread: Halbrook AP run", reply)
        self.assertEqual(len(self.agent.cards), 11)


class VendorEmail(unittest.TestCase):
    """The LE-0944 story through Slack, on the stand-in Gmail: Approve emails Lumenford, Dec 16 brings the revised copy."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.slack = FakeSlack()
        self.g = FakeGmail()
        self.store = GoogleStore(google=self.g, claude=FakeClaude(), cache_dir=Path(self.tmp.name))
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run,
                                inbox_address=self.g.inbox_address)

    def tearDown(self):
        self.tmp.cleanup()

    def test_approve_emails_the_vendor_then_the_revised_copy_comes_back_ready(self):
        self.agent.command("")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "LE-0944")
        draft = self.slack.messages[self.agent.draft_messages[key][1]].text
        self.assertTrue(draft.startswith("*Draft email to Lumenford Electrical (goes to the test inbox):*"))
        self.agent.card_click(key, "approve", MAYA)
        self.assertEqual(len(self.g.sent), 1)
        card = self.slack.messages[self.agent.cards[key].ts]
        outcome = card.blocks[-1]["elements"][0]["text"]
        self.assertIn("✓ Sent by Maya · Email to Lumenford Electrical for a revised invoice "
                      "(ap.agent.demo+lumenford@example.com)", outcome)
        self.assertIn("#search/subject%3A%22Revised%20invoice%20requested%3A%20LE-0944%22|See the email>", outcome)
        le = [e for e in self.store.load_entries() if e["invoice_number"] == "LE-0944"]
        self.assertEqual(le[0]["revision_requested_on"], "2026-12-11")
        self.agent.forget()
        self.agent.command("as of Dec 16")
        [(ts, state)] = list(self.agent.ready_msgs.items())
        le_rows = [r for r in state.results if r.invoice_number == "LE-0944"]
        self.assertEqual(len(le_rows), 1)
        self.assertIn("LE-0944 · Lumenford Electrical · $960.00 · revised copy", str(self.slack.messages[ts].blocks))


class OpenInvoiceLink(unittest.TestCase):
    """Every mismatch card and Ready to post row links to the invoice's email in the test inbox (Google store).
    The link searches Gmail by the email's own Message-ID header and names the inbox with authuser."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.slack = FakeSlack()
        self.g = FakeGmail()
        self.claude = FakeClaude()
        self.store = GoogleStore(google=self.g, claude=self.claude, cache_dir=Path(self.tmp.name))
        self.store.reset()
        self.agent = SlackAgent(self.slack, lambda: self.store, "#ap-agent", run_mod.run,
                                inbox_address=self.g.inbox_address)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def link_for(message_id):
        from apagent import vendor_email
        header = f"<{message_id}@{vendor_email.SEED_DOMAIN}>"
        return slack_blocks.gmail_link("ap.agent.demo@example.com", header)

    def test_the_link_is_a_gmail_search_by_message_id_in_the_named_inbox(self):
        link = slack_blocks.gmail_link("ap.agent.demo@example.com", "<msg-1@seed.example>")
        self.assertEqual(link, "https://mail.google.com/mail/u/?authuser=ap.agent.demo@example.com"
                               "#search/rfc822msgid%3Amsg-1%40seed.example")
        self.assertIsNone(slack_blocks.gmail_link("ap.agent.demo@example.com", ""))
        self.assertIsNone(slack_blocks.gmail_link(None, "<msg-1@seed.example>"))

    def test_every_card_and_every_ready_row_has_its_own_link(self):
        self.agent.command("")
        for key, card in self.agent.cards.items():
            text = self.slack.messages[card.ts].blocks[3]["elements"][0]["text"]   # the Documents block
            self.assertIn(f"<{self.link_for(card.result.message_id)}|Invoice>", text)
        ts, state = next(iter(self.agent.ready_msgs.items()))
        rows = [b["text"]["text"] for b in self.slack.messages[ts].blocks if b.get("block_id", "").startswith("line_")]
        self.assertEqual(len(rows), len(state.results))
        for r, row in zip(state.results, rows):
            self.assertIn(f"<{self.link_for(r.message_id)}|Invoice>", row)

    def test_a_decided_card_and_a_decided_row_keep_their_link(self):
        self.agent.command("")
        key = next(k for k, c in self.agent.cards.items() if c.result.invoice_number == "TH-4422")
        self.agent.card_click(key, "reject", MAYA)
        card = self.agent.cards[key]
        self.assertIn("|Invoice>", self.slack.messages[card.ts].blocks[3]["elements"][0]["text"])
        ts, state = next(iter(self.agent.ready_msgs.items()))
        self.agent.post_click(ts, state.results[0].message_id, "approve", MAYA)
        self.assertIn("|Invoice>", self.slack.messages[ts].blocks[1]["text"]["text"])
        self.assertIn("Posted to Entries", str(self.slack.messages[ts].blocks[2]))

    def test_an_invoice_added_live_links_to_its_own_email(self):
        from apagent import new_invoice
        s = self.store.load_settings()
        inv = new_invoice.make(self.store.load("2026-12-11"), s.client_name, "2026-12-11", "Lumenford", price="7.10")
        self.claude.add(inv)
        self.store.add_invoice(inv)
        self.agent.command("")
        card = next(c for c in self.agent.cards.values() if c.result.invoice_number == inv["invoice_number"])
        self.assertEqual(card.link, self.link_for(inv["message_id"]))


class NoLinkOnLocalFiles(Base):
    def test_local_store_cards_and_rows_have_no_link(self):
        self.start()
        self.assertFalse(any("Open invoice" in t for t in all_text(self.slack)))
        self.assertTrue(all(c.link is None for c in self.agent.cards.values()))


if __name__ == "__main__":
    unittest.main()
