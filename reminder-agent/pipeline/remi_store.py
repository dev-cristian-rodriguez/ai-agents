"""Reminders: storage, time handling and repeat rules, all in code (the model only parses the owner's sentence).

Times are kept as local wall-clock strings ("2026-12-05T09:00") in the configured timezone, so "every Monday at 8"
stays at 8 across daylight-saving changes. state/reminders.json:

    {"next_id": 4, "items": [{"id": "3", "text": "...", "due": "2026-12-05T09:00", "repeat": "none|daily|weekly|
      biweekly|monthly|yearly|weekdays", "day": 5, "state": "pending|sent|done|cancelled", "sent_at": null,
      "nudged": false, "heads_up_for": "<due of the occurrence already announced (yearly)>"}],
     "shopping": ["leche", "huevos"],
     "handled": {"<telegram update id>": "<reply given>"}}
"""
import calendar
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

REPEATS = ["none", "daily", "weekly", "biweekly", "monthly", "yearly", "weekdays"]
KEEP_CLOSED = 100   # finished reminders (sent/done/cancelled) kept for /list history; older ones are dropped
FMT = "%Y-%m-%dT%H:%M"

TEXTS = {
    "es": {
        "help": "Escríbeme lo que quieres recordar, por ejemplo:\n• recuérdame pagar la luz el 5 a las 9\n"
                "• cada lunes a las 8 sacar la basura\n• en 2 horas llamar a mamá\n"
                "• el cumpleaños de Ana es el 14 de marzo\n• agrega leche y huevos a la lista\n\n"
                "Comandos: /list pendientes · /done <id> hecho · /cancel <id> borrar · /snooze <id> 30m|2h|1d\n"
                "Lista de compras: /compras · /compra pan, café · /ya 2 (o /ya pan) · /vaciar",
        "empty": "No tienes recordatorios pendientes.",
        "pending": "📋 Pendientes:",
        "added": "✅ {reply} (id {id})",
        "unclear": "No entendí bien. ¿Me lo dices con qué y cuándo? Ej: «mañana a las 7 ir al gym».",
        "bad_date": "No pude entender la fecha o ya pasó. ¿Me lo repites con día y hora?",
        "no_id": "No encuentro el recordatorio {id}. Mira /list.",
        "done": "👍 Hecho: {text}",
        "done_repeat": "👍 Listo. El próximo es {due}.",
        "cancelled": "🗑️ Borrado: {text}",
        "remind": "⏰ {text}",
        "late": "⏰ {text} (tarde: era para {due})",
        "nudge": "🔔 ¿Ya hiciste esto? {text}  (/done {id})",
        "agenda": "🗓️ Hoy:",
        "agenda_empty": "🗓️ Hoy no tienes recordatorios.",
        "error": "Ahora no pude procesarlo; inténtalo en un rato.",
        "heads_up": "📅 {when}: {text} ({due})",
        "tomorrow": "Mañana",
        "in_days": "En {n} días",
        "snoozed": "😴 Te lo recuerdo {due}: {text}",
        "bad_snooze": "Usa /snooze <id> 30m, 2h o 1d.",
        "list": "🛒 Lista:",
        "list_empty": "🛒 La lista está vacía.",
        "list_added": "🛒 Agregado: {items}",
        "list_removed": "✔️ Quitado: {items}",
        "list_missing": "No está en la lista: {items}. Mira /compras.",
        "list_cleared": "🛒 Lista vaciada.",
        "repeat": {"none": "", "daily": " · cada día", "weekly": " · cada semana", "biweekly": " · cada 2 semanas",
                   "monthly": " · cada mes", "yearly": " · cada año", "weekdays": " · lun-vie"},
    },
    "en": {
        "help": "Tell me what to remember, e.g.:\n• remind me to pay the power bill on the 5th at 9\n"
                "• every Monday at 8 take out the trash\n• in 2 hours call mom\n"
                "• Ana's birthday is March 14\n• add milk and eggs to the list\n\n"
                "Commands: /list pending · /done <id> done · /cancel <id> delete · /snooze <id> 30m|2h|1d\n"
                "Shopping list: /shopping · /buy bread, coffee · /got 2 (or /got bread) · /clear",
        "empty": "No pending reminders.",
        "pending": "📋 Pending:",
        "added": "✅ {reply} (id {id})",
        "unclear": "I didn't get that. What and when? E.g. \"tomorrow at 7 go to the gym\".",
        "bad_date": "I couldn't read the date, or it already passed. Can you say it again with day and time?",
        "no_id": "I can't find reminder {id}. See /list.",
        "done": "👍 Done: {text}",
        "done_repeat": "👍 Done. Next one is {due}.",
        "cancelled": "🗑️ Deleted: {text}",
        "remind": "⏰ {text}",
        "late": "⏰ {text} (late: it was for {due})",
        "nudge": "🔔 Did you do this? {text}  (/done {id})",
        "agenda": "🗓️ Today:",
        "agenda_empty": "🗓️ Nothing for today.",
        "error": "I couldn't process that right now; try again in a while.",
        "heads_up": "📅 {when}: {text} ({due})",
        "tomorrow": "Tomorrow",
        "in_days": "In {n} days",
        "snoozed": "😴 I'll remind you {due}: {text}",
        "bad_snooze": "Use /snooze <id> 30m, 2h or 1d.",
        "list": "🛒 List:",
        "list_empty": "🛒 The list is empty.",
        "list_added": "🛒 Added: {items}",
        "list_removed": "✔️ Removed: {items}",
        "list_missing": "Not on the list: {items}. See /shopping.",
        "list_cleared": "🛒 List cleared.",
        "repeat": {"none": "", "daily": " · daily", "weekly": " · weekly", "biweekly": " · every 2 weeks",
                   "monthly": " · monthly", "yearly": " · yearly", "weekdays": " · Mon-Fri"},
    },
}


def texts(agent) -> dict:
    return TEXTS.get(agent.get("remi.ui_language", "es"), TEXTS["es"])


def tz(agent) -> ZoneInfo:
    return ZoneInfo(agent.get("remi.timezone", "America/Bogota"))


def local_now(agent, now: datetime | None = None) -> datetime:
    """Aware datetime in the owner's timezone."""
    return (now or datetime.now(tz(agent))).astimezone(tz(agent))


def parse_due(value: str, zone: ZoneInfo) -> datetime | None:
    """Model output -> naive local datetime (minute precision), or None if unreadable."""
    try:
        dt = datetime.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(zone).replace(tzinfo=None)
    return dt.replace(second=0, microsecond=0)


def aware(due: str, zone: ZoneInfo) -> datetime:
    return datetime.strptime(due, FMT).replace(tzinfo=zone)


def step(due: datetime, repeat: str, day: int) -> datetime:
    """One occurrence after `due` (naive local). Monthly keeps the original day, clamped to the month's end."""
    if repeat == "daily":
        return due + timedelta(days=1)
    if repeat == "weekly":
        return due + timedelta(days=7)
    if repeat == "biweekly":
        return due + timedelta(days=14)
    if repeat == "yearly":   # same month and day; Feb 29 lands on Feb 28 in other years and comes back in leap years
        return due.replace(year=due.year + 1, day=min(day, calendar.monthrange(due.year + 1, due.month)[1]))
    if repeat == "weekdays":
        nxt = due + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        return nxt
    if repeat == "monthly":
        y, m = (due.year + 1, 1) if due.month == 12 else (due.year, due.month + 1)
        return due.replace(year=y, month=m, day=min(day, calendar.monthrange(y, m)[1]))
    raise ValueError(f"not a repeating reminder: {repeat}")


def next_after(due: str, repeat: str, day: int, now_local_naive: datetime) -> str:
    """Next occurrence strictly after now: missed occurrences are skipped, never sent in a burst."""
    dt = datetime.strptime(due, FMT)
    while dt <= now_local_naive:
        dt = step(dt, repeat, day)
    return dt.strftime(FMT)


def pretty(due: str) -> str:
    return datetime.strptime(due, FMT).strftime("%a %d %b %H:%M")


def find(data: dict, rid: str) -> dict | None:
    return next((r for r in data["items"] if r["id"] == rid and r["state"] in ("pending", "sent")), None)


def add(data: dict, text: str, due: datetime, repeat: str) -> dict:
    rid = str(data.get("next_id", 1))
    data["next_id"] = int(rid) + 1
    r = {"id": rid, "text": text, "due": due.strftime(FMT), "repeat": repeat, "day": due.day, "state": "pending",
         "sent_at": None, "nudged": False}
    data["items"].append(r)
    return r


DURATION_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def parse_duration(text: str) -> timedelta | None:
    """'30m', '2h', '1d' -> timedelta (1 minute to 30 days), else None."""
    text = (text or "").strip().lower()
    if len(text) < 2 or text[-1] not in DURATION_UNITS or not text[:-1].isdigit():
        return None
    d = timedelta(**{DURATION_UNITS[text[-1]]: int(text[:-1])})
    return d if timedelta(minutes=1) <= d <= timedelta(days=30) else None


def snooze(r: dict, now_naive: datetime, d: timedelta) -> None:
    """Back to pending at now + d. A repeating reminder keeps its rule: the snoozed time becomes its next due."""
    r.update(state="pending", due=(now_naive + d).strftime(FMT), nudged=False, sent_at=None)


def purge(data: dict) -> None:
    """Pending reminders always stay; of the finished ones only the last KEEP_CLOSED."""
    closed = [r for r in data["items"] if r["state"] != "pending"]
    drop = {id(r) for r in closed[:-KEEP_CLOSED]} if len(closed) > KEEP_CLOSED else set()
    data["items"] = [r for r in data["items"] if id(r) not in drop]


# Shopping list: plain strings, kept in reminders.json so it shares the store's lock.

def list_add(data: dict, items: list[str]) -> list[str]:
    shopping = data.setdefault("shopping", [])
    have = {s.lower() for s in shopping}
    added = []
    for it in (i.strip() for i in items):
        if it and it.lower() not in have:
            shopping.append(it)
            have.add(it.lower())
            added.append(it)
    return added


def list_remove(data: dict, refs: list[str]) -> tuple[list[str], list[str]]:
    """By number (as /compras shows it) or by name, case-insensitive. Returns (removed, not found)."""
    shopping = data.setdefault("shopping", [])
    gone, missing = [], []
    for ref in (r.strip() for r in refs if r.strip()):
        if ref.isdigit() and 1 <= int(ref) <= len(shopping):
            gone.append(shopping[int(ref) - 1])
        else:
            hit = next((s for s in shopping if s.lower() == ref.lower()), None)
            (gone if hit else missing).append(hit or ref)
    data["shopping"] = [s for s in shopping if s not in gone]
    return gone, missing


def pending(data: dict) -> list:
    return sorted((r for r in data["items"] if r["state"] == "pending"), key=lambda r: r["due"])


def default() -> dict:
    return {"next_id": 1, "items": [], "shopping": []}
