"""The agent from the terminal, with the same words as /ap-run in Slack. Use it to rehearse, or as a fallback.

    python3 agent.py                                  run as of Dec 11
    python3 agent.py as of Dec 16                     run as of Dec 16
    python3 agent.py last week                        only the invoices received in the last 7 days
    python3 agent.py before last week                 only the ones received before that
    python3 agent.py new invoice lumenford qty 200    add a dummy invoice, then run to see it
    python3 agent.py reset                            put the starting data back
    python3 agent.py help
Add --store google to use the Google Sheets and Docs instead of local files.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import commands, new_invoice, rails, settings as settings_mod  # noqa: E402
from apagent.layout import LayoutError  # noqa: E402
from apagent.match import tally  # noqa: E402
from apagent.store import LocalStore, live_google  # noqa: E402
import run as run_mod  # noqa: E402


def handle(text, store):
    """Do what the words say. Returns the lines to show, in Slack or the terminal."""
    cmd = commands.parse(text)
    if cmd.kind == "help":
        return [cmd.problem or commands.HELP]
    if cmd.kind == "reset":
        store.reset()
        return [f"Starting data put back in {store.name}. Every live change and added invoice is undone."]
    try:
        if cmd.kind == "new_invoice":
            s = store.load_settings()
            data = store.load(cmd.as_of)
            inv = new_invoice.make(data, s.client_name, cmd.as_of, **cmd.invoice)
            store.add_invoice(inv)
            when = "" if cmd.as_of == commands.DEMO_DAY else f" as of {cmd.as_of}"
            return [new_invoice.describe(inv), f"Run /ap-run{when} to process it."]
        s, data, results, counts = run_mod.run(store, cmd.as_of, cmd.period)
    except (new_invoice.NewInvoiceError, settings_mod.SettingsError, LayoutError, rails.RailError) as e:
        return [f"Stopped: {e}"]
    return [f"{s.client_name} AP Agent · {store.name} · as of {cmd.as_of}",
            tally(len(data["invoices"]), results),
            f"Entries on record: {counts['added']} added, {counts['updated']} updated, {counts['kept']} left as they were"]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    store = LocalStore()
    if "--store" in argv:
        i = argv.index("--store")
        store = live_google() if argv[i + 1:i + 2] == ["google"] else LocalStore()
        del argv[i:i + 2]
    for line in handle(" ".join(argv), store):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
