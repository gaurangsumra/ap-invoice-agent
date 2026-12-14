"""What the words after /ap-run mean. Slack (step 4) and the terminal (agent.py) both use this, so it is tested
without Slack.

    /ap-run                                   run as of the demo day, Dec 11
    /ap-run as of Dec 16                      run as of another day (waits turn into flags, later emails arrive)
    /ap-run last week                         only invoices received in the last 7 days
    /ap-run before last week                  only invoices received before that
    /ap-run reset                             put the starting data back, undoing any live change
    /ap-run new invoice lumenford qty 200     add a dummy invoice to the test inbox, then run to see it
        options: po PO-10417, no po, item LE-WS20, qty 200, price 6.40, number LE-0950,
                 blank date|total|currency|number, as of Dec 16
    /ap-run help                              this list
"""
import re
from dataclasses import dataclass, field
from datetime import date

DEMO_DAY = "2026-12-11"
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"], start=1)}
HELP = ("Try: /ap-run · /ap-run last week · /ap-run before last week · /ap-run as of Dec 16 · /ap-run reset · "
        "/ap-run new invoice lumenford qty 200 (also: po, no po, item, price, number, blank date)")


@dataclass
class Command:
    kind: str                      # "run", "reset", "new_invoice", "help"
    as_of: str = DEMO_DAY
    period: str = None             # for run: periods.RECENT, periods.OLDER, or None for every invoice
    invoice: dict = field(default_factory=dict)   # for new_invoice: arguments to new_invoice.make
    problem: str = ""              # set when the words were not understood


def _date(words, year=2026):
    text = " ".join(words).strip().lower().replace(",", "")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.fullmatch(r"([a-z]{3})[a-z]*\.? (\d{1,2})(?: (\d{4}))?", text) or None
        m2 = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text)
        if m and m.group(1) in MONTHS:
            mo, d, y = MONTHS[m.group(1)], int(m.group(2)), int(m.group(3) or year)
        elif m2:
            mo, d = int(m2.group(1)), int(m2.group(2))
            y = int(m2.group(3)) if m2.group(3) else year
            y = y + 2000 if y < 100 else y
        else:
            raise ValueError(text)
    return date(y, mo, d).isoformat()


def parse(text):
    from . import periods
    period, rest = periods.find(text)
    if period and not rest.startswith(("new invoice", "reset", "help")):
        cmd = parse(rest)
        if cmd.kind == "run":
            cmd.period = period
            return cmd
    words = (text or "").strip().split()
    low = [w.lower() for w in words]
    as_of = DEMO_DAY
    if "as" in low:
        i = low.index("as")
        if i + 1 < len(low) and low[i + 1] == "of":
            date_words = words[i + 2:i + 5]
            for n in (3, 2, 1):  # "Dec 16 2026", "Dec 16", "2026-12-16"
                try:
                    as_of = _date(date_words[:n])
                    del words[i:i + 2 + n], low[i:i + 2 + n]
                    break
                except (ValueError, IndexError):
                    continue
            else:
                return Command("help", problem=f'Could not read the date after "as of". {HELP}')

    if not low or low == ["run"]:
        return Command("run", as_of)
    if low == ["reset"]:
        return Command("reset", as_of)
    if low[0] == "help":
        return Command("help")
    if low[:2] == ["new", "invoice"]:
        return _new_invoice(words[2:], as_of)
    return Command("help", problem=f'Did not understand "{text.strip()}". {HELP}')


def _new_invoice(words, as_of):
    args, blank = {}, []
    low = [w.lower() for w in words]
    i = 0
    if low[:1] == ["from"]:
        i = 1
    if i >= len(low):
        return Command("help", problem=f"Name the vendor, such as: new invoice lumenford qty 200. {HELP}")
    args["vendor"] = words[i]
    i += 1
    keys = {"po": "po", "item": "item", "qty": "qty", "quantity": "qty", "price": "price", "number": "number"}
    while i < len(low):
        w = low[i]
        if w == "no" and i + 1 < len(low) and low[i + 1] == "po":
            args["no_po"] = True
            i += 2
        elif w == "blank" and i + 1 < len(low):
            blank.append(low[i + 1])
            i += 2
        elif w in keys and i + 1 < len(low):
            args[keys[w]] = words[i + 1]
            i += 2
        else:
            return Command("help", problem=f'Did not understand "{words[i]}" in the new invoice. {HELP}')
    args["blank"] = blank
    return Command("new_invoice", as_of, invoice=args)
