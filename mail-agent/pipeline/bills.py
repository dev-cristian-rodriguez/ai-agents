"""Bills -> Remi. When Iris sorts an email that is a bill with a due date ("Factura EPM, vence el 15"), it adds a
one-off reminder to Remi (the reminder agent next to it) the day before at 09:00:

    "💸 Pagar EPM $182.000 (vence 15/12)"

It writes Remi's own store (reminder-agent/state/reminders.json) through Remi's code and the store's lock, exactly
as Remi's inbox does, so the two never step on each other. Remi then sends it like any reminder; /done, /snooze and
/list work on it.

- The same bill (payee + due date) is added once, even if the email comes twice or a reminder email follows.
- If the day before has passed, it is set for the due day; if that has passed too, nothing is added (the digest still
  lists it).
- config.toml [bills]: to_remi (on/off), remi_folder, days_before, time. Switch: state/bills-off.
"""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path


def remi_store_module(folder: Path):
    """Remi's remi_store.py, imported from its own folder (the agents live side by side in this repo)."""
    pipeline = str(folder / "pipeline")
    if pipeline not in sys.path:
        sys.path.insert(0, pipeline)
    import remi_store
    return remi_store


def parse_day(value: str) -> date | None:
    try:
        return date.fromisoformat((value or "").strip()[:10])
    except ValueError:
        return None


def to_remi(agent, triage_data: dict, payee: str, amount: str, due_iso: str, now: datetime | None = None) -> str | None:
    """Adds the reminder and returns its local due ("2026-12-14T09:00"), or None if nothing was added."""
    from agentkit import Agent, JsonStore

    due = parse_day(due_iso)
    payee = (payee or "").strip()
    if not due or not payee or not agent.get("bills.to_remi", True) or agent.switches.is_off("bills"):
        return None
    key = f"{payee.lower()}|{due.isoformat()}"
    if key in triage_data.setdefault("bills", {}):
        return triage_data["bills"][key] or None
    folder = (agent.home / agent.get("bills.remi_folder", "../reminder-agent")).resolve()
    if not (folder / "pipeline" / "remi_store.py").exists():
        return None
    rs = remi_store_module(folder)
    remi = Agent(folder, home_from_env=False)
    now_local = rs.local_now(remi, now).replace(tzinfo=None, second=0, microsecond=0)
    hh, mm = (int(x) for x in str(agent.get("bills.time", "09:00")).split(":"))
    when = None
    for d in (due - timedelta(days=agent.get("bills.days_before", 1)), due):
        candidate = datetime(d.year, d.month, d.day, hh, mm)
        if candidate > now_local:
            when = candidate
            break
    triage_data["bills"][key] = when.strftime(rs.FMT) if when else ""
    if when is None:
        return None
    text = f"💸 Pagar {payee}{' ' + amount.strip() if amount and amount.strip() else ''} (vence {due.strftime('%d/%m')})"
    if agent.switches.dry_run:
        print(f"[dry-run] Remi reminder {when:%Y-%m-%d %H:%M}: {text}")
        return when.strftime(rs.FMT)
    with JsonStore(folder / "state" / "reminders.json", rs.default()).edit() as data:
        rs.add(data, text, when, "none")
    return when.strftime(rs.FMT)
