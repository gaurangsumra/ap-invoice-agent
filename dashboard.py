"""The scorecard page on its own, for when the background agent isn't running.

    python3 dashboard.py            # the live run log (Google store), http://localhost:8765
    python3 dashboard.py --local    # the local-files run log

The background agent (./agentctl.sh) already serves the same page, so you only need this one without it.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import dashboard  # noqa: E402
from apagent.store import RUN_DIR, LocalStore  # noqa: E402


class LogOnly:
    """Reads the Google store's run log file without signing in to Google."""
    name = "Google Sheets and Docs, invoices from Gmail"

    def load_runs(self):
        import json
        path = RUN_DIR / "runs_google.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true")
    ap.add_argument("--port", type=int, default=dashboard.PORT)
    args = ap.parse_args(argv)
    store = LocalStore() if args.local else LogOnly()
    dashboard.start(lambda: store, port=args.port)
    print(f"Scorecard: http://localhost:{args.port}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
