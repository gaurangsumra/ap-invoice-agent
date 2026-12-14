# Account setup for the AP Agent demo

About 40 minutes. Use the names below as written, so they match the code and the Settings Doc.
Never paste a key into a chat. Keys go only in `~/.ap-agent/.env`.

## 1. Test Gmail (5 min)

1. Open a private browser window and go to accounts.google.com/signup.
2. First name `Halbrook`, last name `AP Demo`.
3. Choose your own address. Try `halbrook.ap.demo@gmail.com`. If it's taken, try `halbrook.apagent.demo` or `halbrook.ap.demo1`.
4. Verify with your phone. Skip all the optional extras.
5. Stay signed in to this account in that window for steps 2 to 4.

This inbox is the agent's shared AP inbox. Vendor notes come back to it tagged, like `halbrook.ap.demo+lumenford@gmail.com`.

## 2. Google Cloud (15 min), signed in as the test Gmail

1. Go to console.cloud.google.com. Accept the terms. No billing account is needed.
2. Click the project picker at the top, then **New project**. Name it `AP Agent Demo`. Leave the organization as "No organization", then click **Create** and select the project.
3. Go to **APIs & Services > Library**. Search for and **Enable** each of these:
   - Gmail API
   - Google Sheets API
   - Google Docs API
   - Google Drive API
4. Go to **APIs & Services > OAuth consent screen**. It may be called **Google Auth Platform**. Click **Get started**.
   - App name: `AP Agent`
   - User support email: the test Gmail
   - Audience: **External**
   - Contact email: the test Gmail
   - Agree, then click **Create**.
5. Under **Audience > Test users**, click **Add users** and add the test Gmail. If you skip this, the sign-in is blocked.
6. Under **Clients** (or **Credentials > Create credentials > OAuth client ID**):
   - Application type: **Desktop app**
   - Name: `AP Agent desktop`
   - Click **Create**, then **Download JSON**.
7. In Terminal:
   ```
   mkdir -p ~/.ap-agent && mv ~/Downloads/client_secret_*.json ~/.ap-agent/client_secret.json
   ```

While the app is in Testing mode, Google ends a sign-in after 7 days. So do step 6 below in the week of the demo, which a weekend setup already is.

## 3. Slack (12 min)

1. Go to slack.com/get-started and create a workspace with the test Gmail.
   - Workspace name: `Halbrook AP Demo`
   - Your name: `Maya` (you play the AP team)
   - Skip inviting teammates.
2. Create three channels: `ap-agent`, `procurement`, `warehouse`.
3. Go to api.slack.com/apps and click **Create New App > From a manifest**.
   - Pick `Halbrook AP Demo`.
   - Choose the **YAML** tab, delete what's there, and paste all of `prototype/setup/slack-app-manifest.yaml`.
   - Click **Next**, then **Create**.
4. Click **Install to Workspace**, then **Allow**.
5. **OAuth & Permissions**: copy the **Bot User OAuth Token** (starts `xoxb-`). This is `SLACK_BOT_TOKEN`.
6. **Basic Information > App-Level Tokens > Generate Token and Scopes**.
   - Name: `socket`
   - Add the scope `connections:write`, then click **Generate**.
   - Copy the token (starts `xapp-`). This is `SLACK_APP_TOKEN`.
7. In Slack, in each of the three channels, type `/invite @AP Agent`.
8. Click your profile picture, then **Profile > ⋮ (more) > Copy member ID** (starts `U`). This one isn't a secret. It goes in the Settings Doc's Contacts table as the AP team's Slack user ID.

## 4. Claude API key (3 min)

1. Go to console.anthropic.com and sign in.
2. Under **Settings > Billing**, add $5 of credit. Reading the 20 PDFs costs well under $1.
3. Under **Settings > API Keys > Create Key**, name it `ap-agent-demo`. Copy the key (starts `sk-ant-`). This is `ANTHROPIC_API_KEY`.

## 5. The keys file (2 min)

In Terminal, from the `prototype` folder:
```
cp setup/env.example ~/.ap-agent/.env
chmod 600 ~/.ap-agent/.env
open -e ~/.ap-agent/.env
```
Fill in the three keys after the `=` signs, with no spaces and no quotes. Leave the last two lines as they are, then save.

## 6. Sign in and check (3 min)

From the `prototype` folder:
```
~/.ap-agent/venv/bin/python setup_google.py
~/.ap-agent/venv/bin/python check_keys.py
```
- `setup_google.py` opens a browser. Sign in as the **test Gmail**, not a personal account. If you see "Google hasn't verified this app", click **Continue**, tick every box, then **Continue** again.
- `check_keys.py` says pass or fail for each key and never prints them.

Then run the agent in the background with `./agentctl.sh install`. `./agentctl.sh status` shows it's up, and `./agentctl.sh restart` picks up a code change.

## 7. The demo

- **Batches.** Ask in a thread in #ap-agent, such as "reconcile last week's invoices", and the run posts into that thread. Then "now go beyond last week" lands in the same thread. `/ap-run last week` covers the 6 invoices from the last 7 days: 2 matched and 4 mismatches (no PO, price above the PO, missing date, fake invoice). `/ap-run before last week` adds the other 14 in a second thread, and the first thread keeps working. Plain `/ap-run` covers all 20.
- **Cards.** Each card names its check from the launch plan, what's wrong, the suggested action and its owner, with a Documents line that opens the invoice, the PO line and the receipt rows. A card with a draft has Send to Luis (or Dana, or Send email for the vendor), Edit draft and Don't send. A flag with nothing to send has Agree, flag it and Not a problem. After a click the card says what happened and links to it: the note, the email, the audit log or the Corrections row. Only the AP team's Slack user can decide.
- **Corrections.** Don't send, Not a problem, or sending an edited draft is recorded as a correction. The thread says who overruled what and that no rule changed. When the team overrules the same kind of mismatch twice, the agent proposes a rule change. The AP lead and Finance IT decide, and nothing changes until they update the Settings Doc.
- **Ready to post.** One row per matched invoice, each with its own Approve and Reject. Approve posts it to Entries and links its row there. There's no Approve all: a person approves every posting in the first four weeks.
- **Contacts.** Maya is the AP team, Luis is procurement and Dana is the warehouse. A tag only reaches someone who is in the channel, so invite Luis to #procurement and Dana to #warehouse.
- **Rerun.** A new run takes the buttons off the older thread's undecided cards for the invoices it covers. Cards decided earlier come back without buttons.
- **Reset.** `/ap-run reset` puts the starting data back and keeps the Slack user IDs. If the Contacts table can't be read, the reset stops before changing anything.

## 8. The dashboard

Open **http://localhost:8765** while the agent runs. It updates every 5 seconds on its own, with no reload. Without the background agent, run `~/.ap-agent/venv/bin/python dashboard.py`. It works on this Mac only.

- **KPIs vs target:** Scope (automation rate), Value (human hours saved), Accuracy (share of mismatches identified) and Reliability (share of runs without errors), each marked On target or Below target.
- **Effort and Cost, latest run:** hours and staff cost for manual processing and with the AP Agent, and the savings. The assumptions are in `config/baseline.json` (7.5 and 60 minutes today, 1 and 20 with the agent, USD 24 an hour). Edit that file and the page picks it up on the next refresh.
- **Counter metrics:** duplicate or fake postings, invoices missed, and the flags on each invoice in the latest run.
- **Runs:** one row per run, newest first, with a chart of the automation rate from the third run.

## 9. The audit log

A Google Sheet, "AP Agent audit log", in the AP Agent demo folder in Drive (`data/run/audit_log.csv` with local files). Every run, click, edited note, correction and reset adds a row, and nothing removes them. Its "Invoice status" tab has one row per invoice with the last decision, who made it and when. To start the demo with an empty log, delete the rows under the header yourself.
