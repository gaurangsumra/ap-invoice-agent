"""The dashboard on this Mac: http://localhost:8765

It reads the run log (runlog.py) and nothing else, so it can't change a run, a rule or an entry.
The background agent serves it (slack_app.py). `python3 dashboard.py` serves it on its own.

    /            the page
    /runs.json   the run log the page draws, re-read every few seconds
"""
import json
import threading
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = Path(__file__).resolve().parent / "dashboard.html"
BASELINE = Path(__file__).resolve().parent.parent / "config" / "baseline.json"
HOST, PORT = "127.0.0.1", 8765   # this Mac only, never the network


def load_baseline(path=BASELINE):
    """Minutes per invoice by hand and with the agent, and the hourly wage. Working assumptions."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def business(row, baseline):
    """Business results for one run row, or None when the run stopped with an error (the page says "No result").
    Clean = matched. Mismatch = held + waiting. Time returned = minutes by hand - minutes with the agent."""
    if row is None or row.get("error") or "matched" not in row:
        return None
    b = {k: Decimal(str(v)) for k, v in baseline.items() if not k.startswith("_")}
    clean, mismatch = row["matched"], row["held"] + row["waiting"]
    by_hand = clean * b["minutes_by_hand_clean"] + mismatch * b["minutes_by_hand_mismatch"]
    with_agent = clean * b["minutes_with_agent_clean"] + mismatch * b["minutes_with_agent_mismatch"]
    returned = by_hand - with_agent
    hours = returned / 60
    return {
        "clean": clean, "mismatch": mismatch,
        "minutes_by_hand": _minutes(by_hand), "minutes_with_agent": _minutes(with_agent),
        "minutes_returned": _minutes(returned), "estimate": True,
        "hours_returned": str(hours.quantize(Decimal("0.1"), ROUND_HALF_UP)),
        "hours_by_hand": str((by_hand / 60).quantize(Decimal("0.1"), ROUND_HALF_UP)),
        "hours_with_agent": str((with_agent / 60).quantize(Decimal("0.1"), ROUND_HALF_UP)),
        "cost_by_hand_usd": str((by_hand / 60 * b["hourly_wage_usd"]).quantize(Decimal("0.01"), ROUND_HALF_UP)),
        "cost_with_agent_usd": str((with_agent / 60 * b["hourly_wage_usd"]).quantize(Decimal("0.01"), ROUND_HALF_UP)),
        "share_pct": int((100 * returned / by_hand).quantize(Decimal("1"), ROUND_HALF_UP)) if by_hand else 0,
        "worth_usd": str((hours * b["hourly_wage_usd"]).quantize(Decimal("0.01"), ROUND_HALF_UP)),
        "received": row["received"], "logged": row["logged"], "matched": row["matched"], "need_person": mismatch,
    }


HOURS_SAVED_TARGET, HOURS_MANUAL_TARGET = 165, 225   # Value target: hours saved of hours by hand a month


def effort(row, baseline):
    """Effort and cost for the latest run: hours to 2 decimals and whole US dollars, each saving the difference of
    the two figures shown, so the table adds up on screen."""
    if row is None or row.get("error") or "matched" not in row:
        return None
    b = {k: Decimal(str(v)) for k, v in baseline.items() if not k.startswith("_")}
    clean, mismatch = row["matched"], row["held"] + row["waiting"]
    q2, q0 = Decimal("0.01"), Decimal("1")
    manual = ((clean * b["minutes_by_hand_clean"] + mismatch * b["minutes_by_hand_mismatch"]) / 60).quantize(q2, ROUND_HALF_UP)
    agent = ((clean * b["minutes_with_agent_clean"] + mismatch * b["minutes_with_agent_mismatch"]) / 60).quantize(q2, ROUND_HALF_UP)
    cost_manual = (manual * b["hourly_wage_usd"]).quantize(q0, ROUND_HALF_UP)
    cost_agent = (agent * b["hourly_wage_usd"]).quantize(q0, ROUND_HALF_UP)
    reads = (row.get("reads") or {})
    n_read = (reads.get("new") or 0) + (reads.get("cached") or 0)
    per = (Decimal(reads["first_read_usd"]) / n_read).quantize(Decimal("0.001"), ROUND_HALF_UP) \
        if n_read and reads.get("first_read_usd") is not None else None
    saved = manual - agent
    return {"invoices": clean + mismatch, "matched": clean, "mismatches": mismatch,
            "hours_manual": str(manual), "hours_agent": str(agent), "hours_saved": str(saved),
            "cost_manual": int(cost_manual), "cost_agent": int(cost_agent), "cost_saved": int(cost_manual - cost_agent),
            "share_pct": int((100 * saved / manual).quantize(q0, ROUND_HALF_UP)) if manual else 0,
            "per_invoice_usd": None if per is None else str(per)}


def accuracy(row):
    """Mismatches missed, counted by invoice, against the answer key. Plus one line per flagged invoice."""
    if row is None or row.get("error") or not row.get("answer_key"):
        return None
    emails = row["answer_key"].get("emails", [])
    expected = [e for e in emails if e["expected"]]
    missed = [e for e in expected if not set(e["expected"]) <= set(e["flagged"])]
    return {"total": len(expected), "flagged": len(expected) - len(missed), "missed": len(missed),
            "matched_flagged": sum(1 for e in emails if not e["expected"] and not e["ok"]),
            "lines": [{"invoice": e["invoice_number"], "flags": e["flagged"]} for e in emails if e["flagged"]]}


def run_lines(runs):
    """One line per run for the Runs table and chart, oldest first. Chat answers are left out."""
    out = []
    for r in runs:
        if r.get("kind") != "run":
            continue
        a = accuracy(r)
        usd = (r.get("claude") or {}).get("cost_usd")
        out.append({"at": r.get("at"), "as_of": r.get("as_of"), "period": r.get("period") or "", "error": r.get("error"),
                    "seconds": r.get("seconds"), "model_usd": None if usd is None else f"{Decimal(usd):.3f}",
                    "invoices": r.get("received"), "matched": r.get("matched"),
                    "mismatches": None if r.get("error") else r.get("held", 0) + r.get("waiting", 0),
                    "missed": a["missed"] if a else None,
                    "rate": None if r.get("error") or r.get("matched") is None else round(
                        100 * r["matched"] / max((r.get("logged") or r["matched"]) - (r.get("replaced") or 0), 1))})
    return out


def _minutes(m):
    """7.5 minutes a matched invoice can leave a half minute. Whole numbers stay whole."""
    m = m.quantize(Decimal("0.1"), ROUND_HALF_UP)
    return int(m) if m == m.to_integral_value() else float(m)


def payload(store, client_name="Halbrook", baseline=None):
    runs = store.load_runs()
    baseline = baseline if baseline is not None else load_baseline()
    latest = next((r for r in reversed(runs) if r.get("kind") == "run"), None)
    finished = next((r for r in reversed(runs) if r.get("kind") == "run" and not r.get("error")), None)
    return {"client": client_name, "store": store.name, "runs": runs, "baseline": baseline,
            "business": business(latest, baseline), "effort": effort(finished, baseline),
            "accuracy": accuracy(finished), "latest": finished, "run_lines": run_lines(runs),
            "value_target_pct": round(100 * HOURS_SAVED_TARGET / HOURS_MANUAL_TARGET, 1)}


def make_handler(store_factory, client_name):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
            elif path == "/runs.json":
                try:
                    body = json.dumps(payload(store_factory(), client_name)).encode()
                    self._send(200, "application/json", body)
                except Exception as e:  # noqa: BLE001 - the page shows the problem
                    self._send(500, "application/json", json.dumps({"error": type(e).__name__}).encode())
            else:
                self._send(404, "text/plain", b"Not found")

        def _send(self, code, kind, body):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the agent log free of page refreshes
            pass
    return Handler


def start(store_factory, client_name="Halbrook", host=HOST, port=PORT):
    """Serve in a background thread. Returns the server (server.shutdown() stops it)."""
    server = ThreadingHTTPServer((host, port), make_handler(store_factory, client_name))
    threading.Thread(target=server.serve_forever, daemon=True, name="dashboard").start()
    return server
