"""What each Claude call costs, from the token counts the API returns with every answer.

Prices are Anthropic's list prices in USD per million tokens (checked 2026-12-12). A cache read is a prompt
the API already holds, and a cache write is the first time it stores one. The prototype does not ask for
caching, so both are usually 0.

A run opens a meter, and every Claude call made inside it adds one record. Calls made outside a meter are
not counted, so tests and one-off scripts cost nothing to track.
"""
import contextlib
import contextvars
from decimal import Decimal

M = Decimal(1_000_000)
PRICES = {  # model: (input, output, cache read, cache write 5 min), USD per million tokens
    "claude-opus-5-5": (Decimal("4"), Decimal("20"), Decimal("0.20"), Decimal("5")),
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10"), Decimal("0.10"), Decimal("2.50")),
}

_meter = contextvars.ContextVar("ap_agent_meter", default=None)


def tokens(usage):
    """The four counts from an API answer's usage, 0 where the API left one out."""
    def n(name):
        return int(getattr(usage, name, 0) or 0)
    return {"input": n("input_tokens"), "output": n("output_tokens"),
            "cache_read": n("cache_read_input_tokens"), "cache_write": n("cache_creation_input_tokens")}


def cost(model, counts):
    """USD for one call, or None when the model has no price here (the dashboard says so)."""
    price = PRICES.get(model) or next((p for m, p in PRICES.items() if (model or "").startswith(m)), None)
    if price is None:
        return None
    pin, pout, pread, pwrite = price
    return (counts["input"] * pin + counts["output"] * pout + counts["cache_read"] * pread
            + counts["cache_write"] * pwrite) / M


def call_record(kind, response, fallback_model):
    """One call: what it was for, which model answered, its tokens and its cost."""
    model = getattr(response, "model", None) or fallback_model
    counts = tokens(getattr(response, "usage", None))
    c = cost(model, counts)
    return {"kind": kind, "model": model, **counts, "cost_usd": None if c is None else str(c.quantize(Decimal("0.000001")))}


class Meter:
    def __init__(self):
        self.calls = []        # one record per Claude call
        self.cached = []       # reads answered from the cache: the record of the call that first read the PDF

    def add(self, record):
        self.calls.append(record)

    def total(self):
        """Tokens and cost for the calls made inside this meter. Cost is None if any call had no price."""
        out = {"calls": len(self.calls), "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        usd = Decimal(0)
        for r in self.calls:
            for k in ("input", "output", "cache_read", "cache_write"):
                out[k] += r[k]
            usd = None if usd is None or r["cost_usd"] is None else usd + Decimal(r["cost_usd"])
        out["cost_usd"] = None if usd is None else str(usd.quantize(Decimal("0.000001")))
        return out


@contextlib.contextmanager
def meter():
    m = Meter()
    token = _meter.set(m)
    try:
        yield m
    finally:
        _meter.reset(token)


def add(kind, response, fallback_model):
    """Count one Claude call in the open meter. Returns its record (also when no meter is open)."""
    record = call_record(kind, response, fallback_model)
    m = _meter.get()
    if m is not None:
        m.add(record)
    return record


def add_call(record):
    """Count a call recorded in an inner meter (one PDF read) in the run's meter too."""
    m = _meter.get()
    if m is not None:
        m.add(record)


def add_cached(record):
    """A read answered from the cache. Costs nothing now. Keeps what the first read cost, if known."""
    m = _meter.get()
    if m is not None:
        m.cached.append(record)
