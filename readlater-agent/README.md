# Lector — read-later agent

Send it links; it keeps an honest 5-line summary of each and, on Saturday morning, sends you the best few you haven't
read. "Best" is rated against `about_me` in `config.toml`.

## How it maps to Jerry

| Jerry | Lector |
| --- | --- |
| Inbox (`dm_bandeja.py`) | `pipeline/lector_inbox.py` (its own bot, or the inbox Relay fills) |
| Classifier: one cheap call, structured answer | One call per link: title, summary, tags, worth (1-5) |
| Daily report | `pipeline/lector_weekend.py` (Saturdays 10:00 Bogotá) |
| `state/<name>-off` switches, dry runs | `inbox-off`, `weekend-off`, `stop-all`, `dry-run` |

## Flow

```
message with links ──► fetch (public http(s) only, ≤ 3 MB, 20 s, redirects checked) ──► text
                   ──► 1 model call: title, summary, tags, worth ──► state/shelf.json ──► "📚 title (N min) …"
Saturday 10:00 ──► best unread (worth, then oldest), not sent in 14 days ──► "☕ Para leer este fin de semana"
```

- The page is data: the model only returns the summary schema.
- It never fetches localhost, your LAN or cloud metadata addresses, even through a redirect.
- A page it can't read (paywall, JavaScript-only, PDF) is still kept, with the link only.
- The same link twice is not fetched again. Up to 3 links per message.

Commands: `/pila` unread, best first · `/leido <id>` mark read · `/help`. English: `/pile`, `/read`.

## Setup

1. As for the other agents: repo at `~/ai-agents/`, `pip install --user -e ~/ai-agents/agent-kit`.
2. `cp .env.example .env && chmod 600 .env`; edit `about_me` in `config.toml`. With Relay in front:
   `[inbox] source = "relay"`.
3. Timers:
   ```bash
   cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now readlater-agent-inbox.timer readlater-agent-weekend.timer
   ```

## Cost

One model call per new link (up to ~60 KB of the page's text, `effort = "low"`). The Saturday pick never calls the
model.

## When something breaks

A crash reaches you on Telegram (at most once every 6 h per pass) and "works again" when it recovers;
`HEALTHCHECK_URL_*` in `.env` for a dead man's switch.

## Tests

From the repo root: `pytest readlater-agent`. Offline, with a fake fetcher and a fake model.
