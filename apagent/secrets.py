"""Keys come from ~/.ap-agent/.env, never from code. This module reads them and never shows them."""
import os
from pathlib import Path

from .rails import mask

ENV_FILE = Path(os.environ.get("AP_AGENT_HOME", Path.home() / ".ap-agent")) / ".env"
NAMES = ["ANTHROPIC_API_KEY", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_CHANNEL"]
PREFIX = {"SLACK_BOT_TOKEN": "xoxb-", "SLACK_APP_TOKEN": "xapp-", "ANTHROPIC_API_KEY": "sk-ant-"}


class Secrets(dict):
    """A dict of keys that prints masked, so a stray print or error never shows a key."""

    def __repr__(self):
        return "Secrets(" + ", ".join(f"{k}={mask(v)}" for k, v in self.items()) + ")"

    __str__ = __repr__


def load(path=ENV_FILE):
    out = Secrets()
    path = Path(path)
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def shape_problems(secrets):
    """Checks that need no network: each key is present and starts the way it should."""
    problems = {}
    for name in NAMES:
        v = secrets.get(name, "")
        if not v:
            problems[name] = "missing"
        elif name in PREFIX and not v.startswith(PREFIX[name]):
            problems[name] = f"should start with {PREFIX[name]}"
    return problems
