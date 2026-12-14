"""Step 1 demo: run the three-way match on the seed data and print every invoice's result.

    python3 run_local.py                     # as of Dec 11, 2026
    python3 run_local.py --as-of 2026-12-16  # waits flagged after 3 working days, and the revised LE-0944 arrives
    python3 run_local.py --price-tolerance 5 # try a rule change without editing settings
    python3 run_local.py --cards             # also print the card text each mismatch gets in Slack
"""
import argparse
import dataclasses
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apagent import data_io, settings as settings_mod  # noqa: E402
from apagent.cards import card_lines, person  # noqa: E402
from apagent.match import DUPLICATE, HELD, READY, REPLACED, WAITING, Matcher, tally, usd  # noqa: E402

OUTCOME = {
    READY: "Ready for approval",
    WAITING: "Waiting for receipt",
    HELD: "Held, mismatch",
    DUPLICATE: "Held, duplicate",
    REPLACED: "Replaced",
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default="2026-12-11")
    ap.add_argument("--price-tolerance")
    ap.add_argument("--approval-limit")
    ap.add_argument("--cards", action="store_true")
    args = ap.parse_args(argv)

    try:
        s = settings_mod.load()
    except settings_mod.SettingsError as e:
        print(e)
        return 1
    rules = s.rules
    if args.price_tolerance:
        rules = dataclasses.replace(rules, price_tolerance_pct=settings_mod._number(args.price_tolerance, "Price tolerance"))
    if args.approval_limit:
        rules = dataclasses.replace(rules, approval_limit_usd=settings_mod._number(args.approval_limit, "Approval limit"))
    s = dataclasses.replace(s, rules=rules)

    data = data_io.load_seed(as_of=args.as_of)
    results = Matcher(s, data["vendors"], data["pos"], data["receipts"], data["entries"], args.as_of).match_all(data["invoices"])

    print(f"\n{s.client_name} AP Agent · {s.steps['3']} · as of {args.as_of}")
    print(f"Assumed rules: price {rules.price_tolerance_pct}% · quantity {rules.quantity_tolerance_pct}% · "
          f"receipt wait {rules.receipt_wait_working_days} working days · "
          + ("AP team approves all\n" if rules.approval_limit_usd is None
             else f"AP team approves up to {usd(rules.approval_limit_usd)}, AP lead above\n"))
    header = f"{'Invoice':<9} {'Vendor':<24} {'PO':<9} {'Amount':>11}  {'Result':<20} {'Approver or owner':<26} Reason"
    print(header)
    print("-" * len(header) + "-" * 40)
    pad = len(header) - len("Reason")
    for r in results:
        reasons = [f.what for f in r.mismatches] or [f.what for f in r.notes] or ["All checks pass"]
        po = r.proposed_po and f"{r.proposed_po}?" or r.po_number or "none"
        who = (person(r.approver, r, s) if r.posting == READY
               else person(r.mismatches[0].owner, r, s) if r.mismatches else "")
        print(f"{r.invoice_number:<9} {r.vendor_name:<24} {po:<9} {usd(r.total):>11}  {OUTCOME[r.posting]:<20} {who:<26} {reasons[0]}")
        for extra in reasons[1:]:
            print(f"{'':<{pad}}{extra}")

    if args.cards:
        print("\nCards in Slack")
        for r in results:
            for f in r.mismatches:
                print(f"\n{r.invoice_number} · {r.vendor_name} · {f.check_name}")
                for line in card_lines(f, r, s):
                    print(f"  {line}")

    received = len(data["invoices"])
    logged = len(results)
    print("\n" + tally(received, results))
    print("Test set built to exercise mismatches, so the match rate is not a forecast.")
    return 0 if received == logged else 2


if __name__ == "__main__":
    sys.exit(main())
