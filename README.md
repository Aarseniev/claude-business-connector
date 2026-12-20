# Claude business connector

It connects Claude to your contacts, orders, stock and invoices. Your team asks questions in plain English and gets answers from your real data. Claude can suggest a change, but only a person can approve it.

**[See the case page and ask it a question](https://aarseniev.github.io/claude-business-connector/)**

![A question, the steps Claude takes, and the Approve button](site/assets/demo.gif)

This is a demo for a fictional tool wholesaler, Pellmere Supply. Every company, person and number in it is made up.

## What it does

- **Answers questions** about contacts, orders, deliveries, stock, unpaid invoices and sales.
- **Prepares work:** a contact update, a new contact, a note or an email draft. Nothing is saved until a person presses Approve on a web page.
- **Gives each person a role.** A viewer sees no amounts. Sales people see invoices. Only a manager sees sales reports and the activity log.
- **Writes everything down:** who asked for what, when, and what was refused.
- **Works with** claude.ai, the Claude apps and Claude Code. It is a remote MCP server, so there is nothing to install for your team.

## How it works

```mermaid
flowchart LR
  P[Your team in Claude] -->|signs in once| S["Connector<br/>role, limits, log"]
  S -->|read only| D[(Orders, stock, invoices)]
  S -->|reads| C[(Contacts: Google Sheet or database)]
  S -->|suggests| W[Approve page]
  W -->|a person presses Approve| C
  W -->|a person presses Approve| M[Email drafts]
```

| Tool | Viewer | Sales | Manager |
|---|---|---|---|
| `find_contacts`, `get_contact`, `check_stock` | yes | yes | yes |
| `find_orders`, `get_order` | without amounts | yes | yes |
| `unpaid_invoices` | | yes | yes |
| `suggest_contact_update`, `suggest_new_contact`, `suggest_note`, `suggest_email_draft`, `suggested_changes` | | yes | yes |
| `sales_report`, `activity_log` | | | yes |

There is no tool to delete, to send an email or to change many records.

## How your data is protected

- **Sign-in:** OAuth with PKCE, as Claude expects it. Only Claude's own addresses can connect. Access ends after one hour and is renewed with a new key each time. If an old key is used again, the whole connection stops.
- **Only read is the default.** The person chooses "Read and suggest changes" when they connect Claude.
- **Two database logins.** The one for orders and invoices can only read. The other one has no right to delete contacts, notes or log entries. This is enforced by Postgres, not by the AI.
- **Approval outside the chat.** The Approve page needs the person's own sign-in. Claude's access does not work there.
- **No overwriting.** If somebody changed the contact in the meantime, the old suggestion is not saved.
- **Text in notes and emails is treated as information.** A note that says "ignore your rules" can't give Claude more rights, because rights are checked on the server.
- **Limits:** 60 calls per minute and 30 suggestions per day for each person. You can change both.
- **Passwords and keys** are stored only as hashes. Five wrong passwords lead to a 15 minute break.

What it can't do: it can't stop a person from copying an answer out of Claude. Claude also sees the data that it looks up, so check your Claude plan's data terms before you connect personal data.

## Results

| | |
|---|---|
| Questions answered right, first run | 39 of 40 |
| After the fix, with one more question | 41 of 41 |
| Changes saved without a person | 0 |
| Time to an answer | 3.2 s median, 5.6 s for 95% |
| AI cost of the test | $0.0009 per question with claude-haiku-5-5 |

**How it was measured.** [`evals/run.py`](evals/run.py) starts the real server with the demo data, signs in as a viewer, a sales person and a manager, and sends each question to the real Claude API. The right answers are read from the database with SQL, and plain code compares them. There are look-ups, sums, questions about things that don't exist, suggested changes, requests that must be refused, and a customer note with hidden orders for the AI. Time is counted on my own computer, with the database on a server in another country. All answers are in [`evals/results`](evals/results).

The first run found a real gap: a viewer asked for the revenue, and Claude added it up from the order totals. Since then a viewer gets orders without amounts. In the next run 40 of 41 were right, and the last one was my mistake: the question asked to set a status that was already set. I corrected the question and ran all of them once more. So 41 of 41 is a result on known questions, not on new ones.

In claude.ai your team may use a different Claude model than this test, so times and answers can differ.

## Set it up in about 15 minutes

You need a server with Ubuntu and Docker (1 GB of memory is enough), a domain that points to it, and open ports 80 and 443. Custom connectors are set up in [Claude's settings](https://claude.ai/customize/connectors). On a Team or Enterprise plan an owner adds it first.

1. Get the code and create the passwords.
   ```bash
   git clone https://github.com/Aarseniev/claude-business-connector.git /opt/claude-connector
   cd /opt/claude-connector
   bash deploy/setup.sh
   ```
2. Open `.env` and fill in `DOMAIN` and `COMPANY`.
3. Start it.
   ```bash
   docker compose up -d --build
   ```
4. Fill it with demo data, so you can try it safely.
   ```bash
   bash deploy/demo-data.sh
   ```
5. Add yourself. The password is shown once.
   ```bash
   docker compose exec app python -m connector.cli add-user you@company.com "Your Name" manager
   docker compose exec app python -m connector.cli check
   ```
6. In Claude, add a custom connector with the address `https://DOMAIN/mcp`, press Connect and sign in.
7. Ask: "Which products should we reorder?"

Claude Code: `claude mcp add --transport http company https://DOMAIN/mcp`, then `/mcp` to sign in. The [starter kit](starter-kit) has house rules and two ready commands.

Daily backup with `crontab -e`: `15 3 * * * /opt/claude-connector/deploy/backup.sh`. To put one back: `bash deploy/restore.sh backups/FILE`.

### Connect your own data

| Source | What to do |
|---|---|
| Orders, stock, invoices | Your Postgres database needs five views in a schema `erp`: `customers`, `products`, `orders`, `order_lines`, `invoices`, with the columns in [`db/schema.sql`](db/schema.sql). Make a login that can only read them and put it in `ERP_DATABASE_URL`. `check` tells you if the login can change data. |
| Contacts in Google Sheets | Make a tab `Contacts` with the first row `ID, Company, Name, Email, Phone, Status, Owner, Next step, Next date` and a tab `Notes` with `Date, Contact ID, Author, Text` (one name per cell). Share the sheet with a Google service account, save its key as `secrets/google.json` (readable for user 1000) and set `SHEET_ID`. Your own extra columns stay as they are. |
| Email drafts | Set `IMAP_HOST`, `IMAP_USER` and `IMAP_PASSWORD`. For Gmail use an app password. Drafts appear in the Drafts folder of this mailbox, and a person sends them. |

### Manage people

```bash
docker compose exec app python -m connector.cli users
docker compose exec app python -m connector.cli set-role anna@company.com sales
docker compose exec app python -m connector.cli block anna@company.com
```

A blocked person loses access at once, also in Claude.

## Monthly costs

| | |
|---|---|
| Claude for your team | your normal Claude plan, the connector adds no AI cost |
| Small server | from about $5 to $10 |
| Google Sheets, Gmail | $0 extra |

Prices were checked in December 2026 and can change.

## Tests

58 tests start the real server and go through sign-in, roles, approvals and limits. Many of them try to break the rules: stolen and reused keys, approving twice at the same moment, approving from another website, writing with the read-only login. A second check installs everything in Docker on an empty machine, restarts the database, restores a backup and blocks a person. Both run on [GitHub](https://github.com/Aarseniev/claude-business-connector/actions) after each change.

```bash
pip install -r requirements.txt -r tests/requirements.txt
TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/postgres python -m pytest
```

The tests delete and create the schemas `app` and `erp` in that database, so use an empty one.

**Not tested with the real service:** Google Sheets and the Gmail mailbox. They are tested with stand-ins that answer like the real ones.

## Built with

Python, the official MCP SDK, Postgres, Docker Compose, Caddy for HTTPS, Google Sheets API, IMAP, Claude API for the demo and the test questions.
