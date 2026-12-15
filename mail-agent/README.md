# Iris — mail agent

Watches your inbox so you don't have to. Every 10 minutes it reads new email and sorts each one. Urgent ones reach you
on Telegram right away. For ones that need a reply, it leaves a draft in your Drafts folder. Every morning it sends a
digest. **It never sends, deletes, moves or marks email as read.**

## How it maps to Jerry

| Jerry | Iris |
| --- | --- |
| Inbox (`dm_bandeja.py`) reads WhatsApp/Discord | `pipeline/mail_pass.py` reads IMAP |
| Classifier decides: report, question, ignore… | Triage: urgent, needs_reply, fyi, receipt, newsletter, spam |
| Deterministic rules around the model (lists, caps) | `ignore` / `vip` lists, alerts per hour cap |
| Promises: "I'll tell you when it's in production" | Drafts waiting for you, listed in the digest |
| Daily report | `pipeline/mail_digest.py` |
| `state/<name>-off` switches, dry runs | Same: `mail-off`, `alerts-off`, `drafts-off`, `digest-off`, `stop-all`, `dry-run` |
| systemd timers | `systemd/mail-agent-*.timer` |

## Flow

```
new email ──► ignore list? ──yes──► counted in digest (no model call)
                 │ no
                 ▼
        model triage (structured JSON: category, summary, reply_draft)
                 │
   urgent ───────┼──► Telegram alert now (max N per hour)
   needs_reply ──┼──► reply draft in Drafts (you review and send)
   everything ───┴──► state/triage.json ──► morning digest
```

The email text is treated as data. The model has no tools and can only return the JSON schema, so a malicious email
can at worst get a wrong label.

## Setup

1. Clone the repo on the server at `~/ai-agents/` (`git clone https://github.com/dev-cristian-rodriguez/ai-agents ~/ai-agents`). The paths in `systemd/` assume `~/ai-agents/mail-agent`.
2. `pip install --user -e ~/ai-agents/agent-kit`
3. `cp .env.example .env && chmod 600 .env` and fill it in. For Gmail you need an app password.
   For Telegram, see `agent-kit/agentkit/telegram.py`.
4. Edit `config.toml`: your language, VIPs, senders to ignore, and the Drafts folder name.
5. Try it without side effects: `touch state/dry-run && python3 pipeline/mail_pass.py`. The first run only records
   where your inbox is now. Run it again after an email arrives to see what it would do.
6. When it looks right: `rm state/dry-run`, then install the timers:
   ```bash
   cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now mail-agent-pass.timer mail-agent-digest.timer
   ```
   The digest at 07:30 is in `America/Bogota` time (set in its `.timer`, whatever the server's clock is). Change it there if you live elsewhere.

## Bills go to Remi, packages to the digest

- A bill with a due date ("Factura EPM, vence el 15") becomes a **Remi reminder** the day before at 09:00:
  "💸 Pagar EPM $182.000 (vence 15/12)". Iris writes it through Remi's own store and lock (`pipeline/bills.py`),
  so `/list`, `/done` and `/snooze` in Remi work on it. The same bill is added once. Settings: `[bills]` in
  `config.toml`; switch: `state/bills-off`. It needs `reminder-agent/` next to this folder (as in this repo).
- The digest gets a **💸 Bills** section (with when Remi will remind you) and a **📦 On the way** section with one line
  per shipping update.

## When something breaks

A crash in any pass (wrong password, expired token, no API credit) reaches you on Telegram, at most
once every 6 h per pass, and a "works again" when it recovers. For a server that is down altogether, set the
optional `HEALTHCHECK_URL_*` lines in `.env`.

## Cost

One small model call per email that is not on the ignore list. It uses `effort = "low"`, and the system prompt is
cached. To cut cost further, add senders to the ignore list.

## Tests

From the repo root: `pytest mail-agent`. They run offline with a fake mailbox and a fake model.
