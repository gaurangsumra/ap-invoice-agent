"""Guardrails: each one must stop the run, or refuse the action, when its rule is broken."""
import copy
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from apagent import data_io, rails, secrets as secrets_mod, settings as settings_mod  # noqa: E402
from apagent.cards import card_lines  # noqa: E402
from apagent.match import Matcher  # noqa: E402

FAKE_KEY = "sk-ant-api03-THIS-IS-A-FAKE-TEST-KEY-1234567890"


def results(as_of="2026-12-11"):
    s = settings_mod.load()
    d = data_io.load_seed()
    return s, d, Matcher(s, d["vendors"], d["pos"], d["receipts"], d["entries"], as_of).match_all(d["invoices"])


class DummyDataOnly(unittest.TestCase):
    def test_seed_data_and_settings_pass(self):
        s, d, _ = results()
        rails.check_dummy_only(d, s)

    def test_a_real_looking_vendor_address_stops_the_run(self):
        d = data_io.load_seed()
        d["vendors"][0]["email"] = "billing@realcompany.com"
        with self.assertRaises(rails.RailError) as ctx:
            rails.check_dummy_only(d)
        self.assertIn("realcompany.com", str(ctx.exception))

    def test_a_real_looking_sender_stops_the_run(self):
        d = data_io.load_seed()
        d["invoices"][3]["email"]["from"] = "Vendor <ap@gmail.com>"
        with self.assertRaises(rails.RailError):
            rails.check_dummy_only(d)

    def test_a_real_looking_contact_stops_the_run(self):
        s = settings_mod.load()
        contacts = copy.deepcopy(s.contacts)
        contacts["procurement"]["email"] = "dana@halbrook.com"
        import dataclasses
        with self.assertRaises(rails.RailError):
            rails.check_dummy_only(data_io.load_seed(), dataclasses.replace(s, contacts=contacts))

    def test_example_must_be_the_last_part(self):
        d = data_io.load_seed()
        d["vendors"][0]["email"] = "billing@example.com"   # a real, reserved domain, but not .example
        with self.assertRaises(rails.RailError):
            rails.check_dummy_only(d)

    def test_seed_files_contain_no_real_domains(self):
        import re
        for f in (ROOT / "data" / "seed").glob("*.json"):
            for addr in re.findall(r"[\w.+-]+@[\w.-]+", f.read_text()):
                self.assertTrue(addr.endswith(".example"), f"{f.name}: {addr}")


class Completeness(unittest.TestCase):
    def test_every_invoice_logged_once_passes(self):
        _, d, r = results()
        rails.check_complete(d["invoices"], r)

    def test_a_dropped_invoice_stops_the_run(self):
        _, d, r = results()
        with self.assertRaises(rails.RailError) as ctx:
            rails.check_complete(d["invoices"], r[:-1])
        self.assertIn("20 received, 19 logged", str(ctx.exception))

    def test_an_invoice_logged_twice_stops_the_run(self):
        _, d, r = results()
        with self.assertRaises(rails.RailError):
            rails.check_complete(d["invoices"], r + r[:1])


class NoPostingWithoutApproval(unittest.TestCase):
    def setUp(self):
        self.s, _, r = results()
        self.by = {x.invoice_number: x for x in r}

    MAYA = {"choice": "approve", "by": "Maya", "user": "U0DEMOMAYA"}

    def test_matched_and_approved_by_its_approver_may_post(self):
        rails.check_can_post(self.by["QF-2291"], self.MAYA, self.s)

    def test_each_wrong_case_is_refused(self):
        cases = [("QF-2291", None), ("QF-2291", {**self.MAYA, "choice": "reject"}),
                 ("QF-2291", {**self.MAYA, "by": ""}), ("TH-4422", self.MAYA),
                 ("PG-3290", self.MAYA), ("LE-0931", self.MAYA),
                 ("QF-2291", {"choice": "approve", "by": "Maya"}),                         # no Slack user
                 ("QF-2291", {"choice": "approve", "by": "Maya", "user": "U0DEMOJORDAN"}),  # right name, wrong person
                 ("QF-2291", {"choice": "approve", "by": "Maya", "user": " "})]
        for number, decision in cases:
            with self.subTest(invoice=number, decision=decision):
                with self.assertRaises(rails.RailError):
                    rails.check_can_post(self.by[number], decision, self.s)

    def test_the_ap_lead_cannot_approve_what_the_ap_team_owns_and_the_reverse(self):
        lead = {"choice": "approve", "by": "Jordan", "user": "U0DEMOJORDAN"}
        with self.assertRaises(rails.RailError) as ctx:
            rails.check_can_post(self.by["QF-2291"], lead, self.s)
        self.assertIn("Only Maya, AP team", str(ctx.exception))
        r = dataclasses.replace(self.by["MB-7735"], approver="ap_lead")
        rails.check_can_post(r, lead, self.s)
        with self.assertRaises(rails.RailError):
            rails.check_can_post(r, self.MAYA, self.s)

    def test_no_slack_user_in_settings_means_nobody_can_approve(self):
        contacts = {**self.s.contacts, "ap_team": {**self.s.contacts["ap_team"], "slack_user": ""}}
        s = dataclasses.replace(self.s, contacts=contacts)
        with self.assertRaises(rails.RailError) as ctx:
            rails.check_can_post(self.by["QF-2291"], self.MAYA, s)
        self.assertIn("No Slack user ID is set for Maya, AP team", str(ctx.exception))


class CopyRules(unittest.TestCase):
    def test_each_rule_is_caught(self):
        cases = {"Price — too high": "em dash", "Wait; then ask": "semicolon", "3 exceptions found": "exception",
                 "Check the colour": "British", "Days 1–3": "en dash", "Cancelled order": "British"}
        for text, words in cases.items():
            with self.subTest(text=text):
                self.assertTrue(any(words in p for p in rails.copy_problems(text)), rails.copy_problems(text))

    def test_clean_text_passes(self):
        for text in ("Flag the invoice · Owner: Maya, AP team", "Analysis of 18 invoices", "Wait 3 working days"):
            self.assertEqual(rails.copy_problems(text), [], text)

    def test_every_card_on_every_demo_day_follows_the_copy_rules(self):
        for as_of in ("2026-12-11", "2026-12-14", "2026-12-16"):
            s, _, r = results(as_of)
            rails.check_copy([line for x in r for f in x.findings for line in card_lines(f, x, s)])

    def test_sheet_headers_settings_labels_and_step_names_follow_the_copy_rules(self):
        from apagent import layout, settings_doc
        texts = [h for tab in (layout.BC_SHEET | layout.RECEIPTS_SHEET).values() for _, h, _ in tab]
        texts += list(settings_mod.RULE_FIELDS.values()) + list(settings_mod.load().steps.values())
        texts += [settings_doc.INTRO]
        rails.check_copy(texts)


class Secrets(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = Path(self.dir.name) / ".env"
        self.env.write_text(f"# test file\nANTHROPIC_API_KEY={FAKE_KEY}\nSLACK_BOT_TOKEN='xoxb-fake-123456'\n"
                            "SLACK_APP_TOKEN=wrong-prefix-123\n")

    def tearDown(self):
        self.dir.cleanup()

    def test_keys_load_but_never_print(self):
        s = secrets_mod.load(self.env)
        self.assertEqual(s["ANTHROPIC_API_KEY"], FAKE_KEY)
        self.assertEqual(s["SLACK_BOT_TOKEN"], "xoxb-fake-123456")
        for shown in (repr(s), str(s), f"{s}"):
            self.assertNotIn(FAKE_KEY, shown)
            self.assertNotIn("xoxb-fake-123456", shown)

    def test_shape_problems_name_the_key_not_the_value(self):
        problems = secrets_mod.shape_problems(secrets_mod.load(self.env))
        self.assertEqual(problems["SLACK_APP_TOKEN"], "should start with xapp-")
        self.assertEqual(problems["SLACK_CHANNEL"], "missing")
        self.assertNotIn("wrong-prefix-123", json.dumps(problems))

    def test_redact_hides_a_key_inside_an_error(self):
        msg = rails.redact(f"401 Unauthorized for key {FAKE_KEY}", [FAKE_KEY])
        self.assertNotIn(FAKE_KEY, msg)
        self.assertIn("sk-a...", msg)

    def test_check_keys_script_never_prints_a_key(self):
        env = {**os.environ, "AP_AGENT_HOME": self.dir.name}
        out = subprocess.run([sys.executable, str(ROOT / "check_keys.py"), "--offline"], env=env, capture_output=True, text=True,
                             timeout=60)
        text = out.stdout + out.stderr
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("xoxb-fake-123456", text)
        self.assertIn("Keys file", text)

    def test_no_key_shaped_text_in_the_code(self):
        import re
        pattern = re.compile(r"(sk-ant-[A-Za-z0-9_-]{20,}|xox[bpa]-[0-9]{6,}|xapp-[0-9]-[A-Za-z0-9]{6,}|AIza[0-9A-Za-z_-]{20,})")
        for f in list(ROOT.rglob("*.py")) + list(ROOT.rglob("*.json")) + list(ROOT.rglob("*.yaml")):
            if "tests" in f.parts:
                continue
            self.assertIsNone(pattern.search(f.read_text(errors="ignore")), f"key-shaped text in {f}")

    def test_secret_files_are_ignored_and_absent(self):
        ignore = (ROOT / ".gitignore").read_text()
        for pattern in (".env", "client_secret*.json", "token*.json"):
            self.assertIn(pattern, ignore)
        for name in (".env", "client_secret.json", "token.json"):
            self.assertFalse(list(ROOT.rglob(name)), f"{name} must live in ~/.ap-agent, not in prototype/")


if __name__ == "__main__":
    unittest.main()
