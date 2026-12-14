"""Chat in plain English: each tool does what it says with code, the model can never approve, post, send or
change a rule, and every failure becomes a plain message. Claude is a scripted stand-in here."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import chat as chat_mod, rails  # noqa: E402
from apagent.store import LocalStore  # noqa: E402


def text(t, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=t)])


def use(name, args, uid="t1"):
    return SimpleNamespace(stop_reason="tool_use",
                           content=[SimpleNamespace(type="tool_use", name=name, input=args, id=uid)])


class ScriptedClaude:
    def __init__(self, *responses, error=None):
        self.responses, self.error, self.calls = list(responses), error, []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.calls.append(json.loads(json.dumps(kw["messages"], default=lambda o: o.__dict__)))
        self.kw = kw
        if self.error:
            raise self.error
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LocalStore(folder=self.tmp.name)
        self.store.reset()
        self.runs = []

    def tearDown(self):
        self.tmp.cleanup()

    def chat(self, *responses, error=None):
        self.claude = ScriptedClaude(*responses, error=error)
        return chat_mod.Chat(self.claude, lambda: self.store,
                             lambda as_of: self.runs.append(as_of) or f"Posted run as of {as_of}",
                             secrets=["sk-ant-secret-xyz"])

    def tool(self, name, args):
        out, blocks = self.chat(text("x")).tool(name, args, "c1")
        return json.loads(out) if out.startswith("{") else out


class Limits(unittest.TestCase):
    def test_there_is_no_tool_to_approve_post_send_or_change_a_rule(self):
        names = {t["name"] for t in chat_mod.TOOLS}
        self.assertEqual(names, {"run_agent", "lookup", "settings", "what_if", "add_invoice", "reset"})

    def test_the_instructions_say_so_and_follow_the_copy_rules(self):
        self.assertIn("You cannot approve, post or send anything", chat_mod.SYSTEM)
        self.assertIn("Never work out an amount", chat_mod.SYSTEM)
        instructions = chat_mod.SYSTEM.replace('Say "mismatch", never "exception".', "")  # the one deliberate use
        rails.check_copy([instructions] + [t["description"] for t in chat_mod.TOOLS])

    def test_tidy_keeps_any_model_reply_inside_the_copy_rules(self):
        out = chat_mod.tidy("Three exceptions — TH-4422; and an Exception here")
        self.assertEqual(rails.copy_problems(out), [])
        self.assertIn("mismatches", out)


class Tools(Base):
    def test_lookup_one_invoice_gives_the_cards_facts(self):
        out = self.tool("lookup", {"invoice_number": "th 4422"})
        [inv] = out["invoices"]
        self.assertEqual((inv["invoice"], inv["result"], inv["total"]), ("TH-4422", "held, mismatch", "$4,944.00"))
        self.assertTrue(inv["mismatches"][0]["suggested_action"].endswith("Owner: Luis, Procurement"))

    def test_lookup_gives_dates_lines_and_entry_status(self):
        out = self.tool("lookup", {})
        self.assertEqual(out["dates"]["invoice_date_earliest"], "2026-11-14")   # PG-3290, the duplicate
        self.assertEqual(out["dates"]["invoice_date_latest"], "2026-12-10")
        self.assertEqual((out["dates"]["received_earliest"], out["dates"]["received_latest"]), ("2026-12-01", "2026-12-11"))
        self.assertEqual(out["dates"]["no_invoice_date"], ["LE-0944"])
        qf = next(i for i in out["invoices"] if i["invoice"] == "QF-2291")
        self.assertEqual((qf["invoice_date"], qf["received"]), ("2026-11-30", "2026-12-03"))
        self.assertEqual(qf["lines"][0], {"item": "QF-HB1040", "description": "Hex bolt M10 x 40", "qty": 2000,
                                          "unit": "EA", "unit_price": "$0.42", "amount": "$840.00"})
        self.assertEqual(qf["in_entries"]["status"], "not entered yet")   # no run has written entries here
        pg = next(i for i in out["invoices"] if i["invoice"] == "PG-3290")
        self.assertEqual((pg["in_entries"]["status"], pg["in_entries"]["posted_on"]), ("posted", "2026-11-24"))
        le = next(i for i in out["invoices"] if i["invoice"] == "LE-0944")
        self.assertEqual(le["invoice_date"], "not on the invoice")

    def test_lookup_filters(self):
        waiting = {i["invoice"] for i in self.tool("lookup", {"result": "waiting"})["invoices"]}
        self.assertEqual(waiting, set())   # Dec 11: the older waits are past their 3 working days
        held = {i["invoice"] for i in self.tool("lookup", {"result": "mismatch"})["invoices"]}
        self.assertIn("LE-0931", held)
        vendor = {i["invoice"] for i in self.tool("lookup", {"owner": "vendor"})["invoices"]}
        self.assertEqual(vendor, {"LE-0944"})
        matched = self.tool("lookup", {"result": "matched"})
        self.assertEqual(matched["count"], 10)
        self.assertTrue(all("approver" in i for i in matched["invoices"]))

    def test_lookup_changes_nothing(self):
        before = self.store.load_entries()
        self.tool("lookup", {})
        self.assertEqual(self.store.load_entries(), before)

    def test_what_if_5_percent_shows_what_would_change_and_saves_nothing(self):
        out = self.tool("what_if", {"rule": "price_tolerance_pct", "value": "5"})
        self.assertEqual((out["now"], out["would_be"], out["saved"]), ("2", "5", False))
        self.assertEqual([c["invoice"] for c in out["changed"]], ["TH-4422"])
        self.assertEqual(out["changed"][0]["after"], "matched, ready for approval")
        self.assertEqual((out["matched_now"], out["matched_would_be"]), (10, 11))
        self.assertEqual(str(self.store.load_settings().rules.price_tolerance_pct), "2")

    def test_what_if_a_lower_approval_limit_moves_the_big_invoice_to_the_ap_lead(self):
        out = self.tool("what_if", {"rule": "approval_limit_usd", "value": "$10,000"})
        mb = next(c for c in out["changed"] if c["invoice"] == "MB-7735")
        self.assertEqual((mb["before_approver"], mb["after_approver"]), ("Maya, AP team", "Jordan, AP lead"))

    def test_what_if_with_a_value_that_is_not_a_number_is_an_error(self):
        with self.assertRaises(Exception):
            self.tool("what_if", {"rule": "price_tolerance_pct", "value": "five"})

    def test_settings_reads_rules_contacts_and_owners(self):
        out = self.tool("settings", {})
        self.assertEqual(out["rules"]["Price tolerance (%)"], "2")
        self.assertEqual(out["owners"]["Price above the PO"], "Procurement")

    def test_add_invoice_puts_a_dummy_invoice_in_the_inbox(self):
        out = self.tool("add_invoice", {"vendor": "Lumenford", "qty": "200"})
        self.assertTrue(out.startswith("Added LE-0945 from Lumenford Electrical"))
        self.assertEqual(len(self.store.load("2026-12-11")["invoices"]), 21)

    def test_run_agent_runs_with_the_date_asked(self):
        c = self.chat(text("x"))
        c.tool("run_agent", {"as_of": "2026-12-14"}, "c1")
        c.tool("run_agent", {}, "c1")
        self.assertEqual(self.runs, ["2026-12-14", "2026-12-11"])
        with self.assertRaises(ValueError):
            c.tool("run_agent", {"as_of": "next week"}, "c1")

    def test_reset_only_happens_after_the_confirm_button(self):
        self.store.add_invoice  # noqa: B018
        c = self.chat(text("x"))
        c.tool("add_invoice", {"vendor": "lumenford"}, "c1")
        out, blocks = c.tool("reset", {}, "c1")
        self.assertIn("Nothing has been reset yet", out)
        self.assertEqual(len(self.store.load("2026-12-11")["invoices"]), 21)   # not yet
        self.assertEqual(blocks[0]["elements"][0]["action_id"], "reset_confirm")
        self.assertIn("Done", c.confirm_reset("c1"))
        self.assertEqual(len(self.store.load("2026-12-11")["invoices"]), 20)
        self.assertIn("earlier message", c.confirm_reset("c1"))               # one click, one reset


class Conversation(Base):
    def test_a_question_uses_a_tool_then_answers(self):
        c = self.chat(use("lookup", {"invoice_number": "TH-4422"}, "u1"),
                      text("TH-4422 is held — the price is above the PO; Luis owns it."))
        answer, blocks = c.reply("c1", "why is TH-4422 held?")
        self.assertEqual(rails.copy_problems(answer), [])
        result = self.claude.calls[1][-1]["content"][0]
        self.assertEqual((result["type"], result["tool_use_id"]), ("tool_result", "u1"))
        self.assertIn("TH-4422", result["content"])
        self.assertEqual(self.claude.kw["model"], "claude-opus-5-5")
        self.assertEqual(self.claude.kw["output_config"], {"effort": "low"})

    def test_a_tool_error_goes_back_to_the_model_not_to_the_user_as_a_crash(self):
        c = self.chat(use("what_if", {"rule": "price_tolerance_pct", "value": "lots"}),
                      text("That value is not a number, try 5."))
        answer, _ = c.reply("c1", "what if tolerance is lots")
        self.assertTrue(self.claude.calls[1][-1]["content"][0]["is_error"])
        self.assertEqual(answer, "That value is not a number, try 5.")

    def test_a_model_that_keeps_calling_tools_is_stopped(self):
        c = self.chat(use("settings", {}))
        answer, _ = c.reply("c1", "loop forever")
        self.assertIn("too many steps", answer)
        self.assertEqual(len(self.claude.calls), chat_mod.MAX_STEPS)

    def test_an_api_failure_is_a_plain_message_and_never_shows_a_key(self):
        c = self.chat(error=RuntimeError("auth failed for sk-ant-secret-xyz"))
        answer, _ = c.reply("c1", "hi")
        self.assertTrue(answer.startswith("Sorry, I hit a problem"))
        self.assertNotIn("sk-ant-secret-xyz", answer)
        self.assertEqual(c.history["c1"], [])

    def test_a_refusal_gets_a_polite_answer(self):
        c = self.chat(SimpleNamespace(stop_reason="refusal", content=[]))
        answer, _ = c.reply("c1", "something odd")
        self.assertIn("I can't help with that one", answer)

    def test_reset_in_chat_returns_the_confirm_button(self):
        c = self.chat(use("reset", {}), text("Click the button to confirm."))
        answer, blocks = c.reply("c1", "start over")
        self.assertEqual(blocks[0]["elements"][0]["text"]["text"], "Yes, reset everything")

    def test_history_is_kept_per_conversation_and_trimmed_cleanly(self):
        c = self.chat(text("ok"))
        for i in range(30):
            c.reply("c1", f"message {i}")
        h = c.history["c1"]
        self.assertLessEqual(len(h), chat_mod.HISTORY)
        self.assertEqual((h[0]["role"], type(h[0]["content"])), ("user", str))
        c.reply("c2", "other")
        self.assertEqual(len(c.history["c2"]), 2)

    def test_tool_turns_survive_trimming_in_pairs(self):
        c = self.chat(use("settings", {}, "a"), text("done"))
        for i in range(12):
            self.claude.responses = [use("settings", {}, f"a{i}"), text("done")]
            c.reply("c1", f"q{i}")
        h = c.history["c1"]
        self.assertEqual((h[0]["role"], type(h[0]["content"])), ("user", str))
        for i, m in enumerate(h):
            if m["role"] == "user" and isinstance(m["content"], list):
                self.assertEqual(h[i - 1]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
