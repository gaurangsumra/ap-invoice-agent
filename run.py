"""Steps 1 to 3 of the run, against local files (works now) or the Google stand-ins (after setup_google.py).

    python3 run.py                      # match every invoice and write unposted entries to local files
    python3 run.py --store google       # the same against the Google Sheets and the Settings Doc
    python3 run.py --as-of 2026-12-16   # three working days later: both waits turn into flags
    python3 run.py --reset              # put the starting data back first
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import audit, channels, entries as entries_mod, periods, rails, runlog, settings as settings_mod, usage  # noqa: E402
from apagent.layout import LayoutError  # noqa: E402
from apagent.match import Matcher, tally  # noqa: E402
from apagent.store import LocalStore, live_google  # noqa: E402


def run(store, as_of, period=None):
    """One run over the invoices of a period (periods.py: the last 7 days, before that, or all when None). Every run, finished or stopped, adds a row to the run log the dashboard reads, and its rows to the
    audit log: the run's own row, then one per invoice checked."""
    started = time.monotonic()
    run_id = audit.run_id()
    with usage.meter() as m:
        try:
            s = store.load_settings()
            data = store.load(as_of)
            rails.check_dummy_only(data, s)
            arrived = data["invoices"]              # every email by the run date, for the quiet channel check
            data["invoices"] = periods.select(arrived, as_of, period)
            results = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], as_of).match_all(data["invoices"])
            rails.check_complete(data["invoices"], results)
            new_entries, counts = entries_mod.write_run(data["entries"], results, data["invoices"], data["pos"])
            store.save_entries(new_entries)
        except Exception as e:
            row = runlog.run_row(store, as_of, started, m, error=f"{type(e).__name__}: {e}"[:300])
            row["period"] = periods.label(as_of, period)
            _log(store, row)
            audit.record(store, audit.run_rows(row, None, None, run_id))
            raise
    data["entries_after"] = new_entries
    data["run_id"] = run_id
    data["quiet_channels"] = channels.quiet(arrived, as_of)
    data["period"] = periods.label(as_of, period)
    row = runlog.run_row(store, as_of, started, m, results, len(data["invoices"]), entries=new_entries)
    row["period"] = data["period"]
    row["quiet_channels"] = data["quiet_channels"]
    _log(store, row)
    audit.record(store, audit.run_rows(row, results, counts, run_id)
                 + [audit.row("Channel alert", result="Alert", details=channels.alert_text(q), run=run_id)
                    for q in data["quiet_channels"]])
    return s, data, results, counts


def _log(store, row):
    try:
        runlog.append(store, row)
    except Exception as e:  # noqa: BLE001 - the dashboard missing a row never stops a run
        print(f"Run log not written: {type(e).__name__}", file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", choices=["local", "google"], default="local")
    ap.add_argument("--as-of", default="2026-12-11")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--period", choices=[periods.RECENT, periods.OLDER], default=None,
                    help="recent: the last 7 days. older: before that. Default: every invoice")
    args = ap.parse_args(argv)
    store = live_google() if args.store == "google" else LocalStore()
    if args.reset:
        store.reset()
        audit.record(store, [audit.row("Reset the starting data", who="run.py on this Mac")])
        print(f"Starting data put back in {store.name}")
    try:
        s, data, results, counts = run(store, args.as_of, args.period)
    except (settings_mod.SettingsError, LayoutError, rails.RailError) as e:
        print(f"Stopped: {e}")
        return 1
    print(f"{s.client_name} AP Agent · {s.steps['1']}, {s.steps['2']}, {s.steps['3']} · {store.name} · as of {args.as_of}")
    if data.get("period"):
        print(f"Invoices {data['period']}")
    print(tally(len(data["invoices"]), results))
    print(f"Entries on record: {counts['added']} added, {counts['updated']} updated, {counts['kept']} left as they were")
    for q in data.get("quiet_channels", []):
        print(channels.alert_text(q))
    return 0


if __name__ == "__main__":
    sys.exit(main())
