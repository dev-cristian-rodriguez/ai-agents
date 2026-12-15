# Atlas — scheduled tasks agent

Recurring work, written in plain language. You list tasks in `tasks.toml`, for example a morning briefing, a weekly
price check, a Friday research summary or a monthly review. Atlas runs each one when it is due and sends you the
result on Telegram. Each run is a Claude Code job in its own folder, without shell access unless a task asks for it.

## How it maps to Jerry

| Jerry | Atlas |
| --- | --- |
| Encargos (`encargo.py`): Claude Code in its own folder, ENCARGO.md → ENTREGA.json | Jobs (`agentkit.jobs`): TASK.md → DELIVERY.json, retried from PROGRESS.md |
| systemd timers decide when each piece runs | `tasks.toml` schedules, checked every minute by `pipeline/task_pass.py` |
| Delivery only to whoever asked; files checked before they leave the server | Result only to your Telegram chat; files must be regular files inside the job folder |
| Caps on parallel work and spend | `max_per_pass`, `max_per_day` |
| "Noted before and after": a restart never repeats a step | `last_run` is saved before the job starts, so a killed job is not relaunched every minute |
| `state/<name>-off` switches, dry runs | `tasks-off`, `task-<name>-off`, `stop-all`, `dry-run` |

## Flow

```
every minute ─► tasks.toml ─► due? ──no──► wait
                                │ yes (and not switched off, and under the caps)
                                ▼
                 jobs/<id>/TASK.md  (your prompt + today's date, timezone, language)
                                │
                 Claude Code works in that folder (web search/fetch, files) ─► DELIVERY.json
                                │
              ok ───────────────┼──► 🗓 result on Telegram (text + files)
              no delivery ──────┴──► ⚠️ short failure notice (details in jobs/<id>/run.log)
```

Schedules: `daily 08:00`, `weekdays 07:30`, `weekly mon 09:00`, `weekly mon,thu 18:00`, `monthly 1 10:00`,
`every 6h`, `every 30m`. Times are read in `config.toml`'s `timezone`.

- **Memory between runs:** each task keeps `state/notes/<name>.md`. The job reads it as `PREVIOUS_NOTES.md` and
  writes `NOTES.md` for next time, so "the TRM moved 1% since yesterday" or "the price dropped" work.
- **Quiet runs:** a task can say "tell me only if…". When nothing happened, the job returns an empty result and
  you get no message (the run still counts in `--list`).
- Examples in `tasks.toml`: the morning briefing, the **TRM** on weekdays at 08:30 (only when it moves 1% or more),
  and a daily price watch (turned off until you put in a real URL).
- A task you just added waits for its next slot; it doesn't run for slots before it existed.
- If the server was off and missed several slots, the task runs **once** when the server comes back.

## Setup

1. Clone the repo on the server at `~/ai-agents/` (`git clone https://github.com/dev-cristian-rodriguez/ai-agents ~/ai-agents`). The paths in `systemd/` assume `~/ai-agents/task-agent`.
2. `pip install --user -e ~/ai-agents/agent-kit`. Claude Code must be installed and logged in for the same user
   (`claude`, then `/login`).
3. `cp .env.example .env && chmod 600 .env` and fill in the Telegram bot token and chat id. For Telegram, see
   `agent-kit/agentkit/telegram.py`.
4. Edit `config.toml` (timezone, language, caps) and `tasks.toml` (your tasks).
5. Check them: `python3 pipeline/task_pass.py --list`. Try one for real: `python3 pipeline/task_pass.py --run morning-briefing`.
6. Dry run of the scheduler: `touch state/dry-run && python3 pipeline/task_pass.py`. It prints what would run and
   runs nothing.
7. When it looks right: `rm state/dry-run`, then install the timer:
   ```bash
   cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now task-agent-pass.timer
   ```

## When something breaks

A crash in any pass (wrong password, expired token, no API credit) reaches you on Telegram, at most
once every 6 h per pass, and a "works again" when it recovers. For a server that is down altogether, set the
optional `HEALTHCHECK_URL_*` lines in `.env`.

## Cost

Each run is a full Claude Code session with web access, so it costs more than a single model call. The default
`max_per_day = 10` is a safety net. The cost of each run is saved in `state/tasks.json` (`last_usd`, and per day
in `usd`); set `max_usd_per_day` to stop starting tasks once a day's runs cost that much. Finished job folders are
deleted after `[jobs] keep_days` (30). Keep schedules
as sparse as the task needs: `every 30m` with web research adds up fast.

## Tests

From the repo root: `pytest task-agent`. They run offline with a fake Claude runner.
