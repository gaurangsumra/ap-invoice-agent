"""Check that each key in ~/.ap-agent/.env works, without printing any key.

    ~/.ap-agent/venv/bin/python check_keys.py
    python3 check_keys.py --offline     # only checks each key is there and shaped right, no network
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import google_io, secrets as secrets_mod  # noqa: E402
from apagent.rails import redact  # noqa: E402


def main():
    s = secrets_mod.load()
    shown = list(s.values())
    print(f"Keys file: {secrets_mod.ENV_FILE} ({'found' if s else 'not found'})")
    for name, problem in secrets_mod.shape_problems(s).items():
        print(f"  {name}: {problem}")

    def check(label, fn):
        try:
            print(f"  {label}: works. {fn()}")
        except Exception as e:  # noqa: BLE001  any failure is reported, with keys masked
            print(f"  {label}: fails. {redact(e, shown)[:200]}")

    if "--offline" in sys.argv:
        return
    if s.get("ANTHROPIC_API_KEY"):
        def claude():
            import anthropic
            anthropic.Anthropic(api_key=s["ANTHROPIC_API_KEY"]).models.list(limit=1)
            return "Claude API answered"
        check("Claude API key", claude)
    if s.get("SLACK_BOT_TOKEN"):
        def bot():
            from slack_sdk import WebClient
            r = WebClient(token=s["SLACK_BOT_TOKEN"]).auth_test()
            return f"signed in as {r['user']} in {r['team']}"
        check("Slack bot token", bot)
    if s.get("SLACK_APP_TOKEN"):
        def app():
            from slack_sdk import WebClient
            WebClient().apps_connections_open(app_token=s["SLACK_APP_TOKEN"])
            return "Socket Mode connection allowed"
        check("Slack app token", app)
    print(f"  Google sign-in file: {'found' if google_io.CLIENT_SECRET.exists() else 'not found'} at {google_io.CLIENT_SECRET}")
    print(f"  Google sign-in done: {'yes' if google_io.TOKEN.exists() else 'not yet, run setup_google.py'}")


if __name__ == "__main__":
    main()
