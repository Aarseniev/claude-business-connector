# Claude Code starter kit

A small folder that makes Claude Code ready for one company. It connects to the same server as claude.ai, with the same roles and the same Approve step.

| File | What it does |
|---|---|
| `CLAUDE.md` | facts about the company and house rules |
| `.mcp.json` | the address of the connector, without any password |
| `.claude/settings.json` | reading is allowed, suggestions ask first, files with passwords are closed |
| `.claude/skills/morning-brief` | `/morning-brief`: what is due today |
| `.claude/skills/overdue-invoices` | `/overdue-invoices`: payment reminders as drafts |

1. Copy the folder to your computer and put your own address into `.mcp.json`.
2. Open Claude Code in the folder and allow the server `company`.
3. Type `/mcp`, choose `company` and sign in.
4. Type `/morning-brief`.

The address in the file is the public demo with made-up data, so you can try it first.
