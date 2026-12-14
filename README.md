# AP invoice agent

An agent for an accounts payable (AP) team. It reads emailed invoices, enters each one on record, matches it against the purchase order (PO) and the goods receipt, and sends every mismatch to the person who owns it as a Slack card with a drafted next step. Nothing posts until someone on the AP team clicks Approve.

I built it as the working prototype behind a 30-day launch plan for Vantore, a fictional mid-size industrial parts manufacturer whose AP team keys about 750 invoices a month by hand. The plan is in [docs/launch-plan.pdf](docs/launch-plan.pdf), and a 7-minute demo of the agent running in Slack, Gmail and Sheets is in [this Drive folder](https://drive.google.com/drive/folders/1iXE32RZmppjP36920-9J-zYJoUCVtq77). Every vendor, PO, receipt and invoice here is invented, on `.example` domains.

## How the work is split

Claude does two things. It reads each invoice PDF into fields (one request per invoice, answer held to a JSON schema, about 1.4 cents a read), and it answers the AP team's questions in Slack. Everything that decides money is code: the match, the math, duplicate and fraud checks, routing to an owner and posting. The note to an owner comes from a fixed template filled with the run's facts, so the wording is the same on every run. A person approves every posting.

## The five steps

1. **Invoice arrives.** The agent reads the PDF from the shared inbox.
2. **Invoice entry on record.** One entry per invoice in the ERP stand-in, a Google Sheet.
3. **Three-way match.** Six checks against the PO and the receipt, with price and quantity tolerances as settings.
4. **Mismatches flagged and chased.** A Slack card per mismatch, with the owner, links to the invoice, PO and receipt, and a drafted note.
5. **Approval and posting.** The AP team approves each invoice in Slack, and it posts to the entries sheet.

| Check | Fails when | Goes to |
|---|---|---|
| Duplicate or unknown sender | Same vendor and invoice number, or a sender not on record | AP team |
| Invoice usable | A field can't be read | Vendor, asked for a revised invoice |
| PO and receipt usable and match | Blanks, a closed PO, or the PO number or item differs | Procurement or warehouse |
| Vendor and item (invoice vs PO) | No PO found, or wrong vendor or item | Procurement, with the likely PO |
| Price and currency (invoice vs PO) | Other currency, or price outside tolerance | Procurement |
| Quantity (invoice vs PO and receipt) | Above the quantity ordered or received | Warehouse or procurement |

## Guardrails

- A run stops unless every invoice received is logged once.
- Posting needs the named approver's click. A failed read leaves the fields blank, so the invoice fails "Invoice usable" and waits for a person.
- Lookalike sender domains and changed bank details are held for the AP team to check with the vendor by phone.
- Notes to vendors go only to the test inbox's tagged address, and the agent never reads its own note as a new invoice.
- When the team overrules the same kind of mismatch twice, the agent proposes a rule change. It never changes a rule itself. The AP lead does that in the Settings Doc.
- Google access is limited to files the agent created and the test inbox. Slack runs in Socket Mode with no public URL. Keys live outside the repo and are masked in every output.

## Run it with no keys

Python 3 and nothing to install:

```
python3 run_local.py --cards          the match for every invoice, with each card's text
python3 run.py                        steps 1 to 3 on local files, entries written to data/run/
python3 agent.py last week            the demo batch: 6 invoices from the last 7 days, 4 mismatches
python3 agent.py before last week     the other 14
python3 agent.py as of Dec 16         three working days later: the revised invoice and the channel alert
python3 agent.py reset                start over
```

The offline run on the Dec 11 inbox gives 20 invoices received, 20 logged, 10 matched and 10 held. The test set was built to exercise mismatches, so that rate isn't a forecast.

## Tests

```
python3 -m unittest discover -s tests
```

476 tests. Two skip without the Google client library.

## Live setup

Slack (cards and buttons), Gmail (the test inbox), Google Sheets and Docs (stand-ins for the ERP, the warehouse receipts and the settings) and the Claude API (reading PDFs and the chat). Account setup is in [setup/SETUP.md](setup/SETUP.md). Keys go in `~/.ap-agent/.env`, outside this folder.

## Where things are

- `apagent/match.py`: the six checks and suggested actions
- `apagent/reader.py`: the PDF read, with its schema and read cache
- `apagent/rails.py`: the guardrails above
- `apagent/corrections.py`, `apagent/learning.py`: how corrections turn into proposed rule changes and better drafts
- `config/settings.json`: tolerances, contacts and owners (live, these come from the Settings Doc)
- `config/baseline.json`: the minutes and wage behind the dashboard's business metrics
- `data/seed/`: the dummy data. `data/answer_key.json`: what a careful AP clerk would flag on each invoice
