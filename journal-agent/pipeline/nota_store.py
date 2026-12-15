"""Nota's notebook: one JSON line per entry, one file per month (state/journal/2026-12.jsonl). Plain files you can
read, grep or back up; entries are only ever appended.

    {"id": "m1-...", "at": "2026-12-13T19:04", "text": "...", "source": "text|voice"}

Search is local and simple on purpose (no embeddings, nothing leaves the server to search): words of the question
matched against each entry, accents and case ignored, newest first on ties.
"""
import fcntl
import json
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

FMT = "%Y-%m-%dT%H:%M"
STOP = set("""a al algo como con cual cuando de del el ella ellos en entre era es esa ese eso esta este esto fue ha
hay la las le lo los me mi mis muy no nos o para pero por que se si sin sobre su sus te ti tu un una uno y ya yo
about and are for from how the this that what when where which who why with you was were did does""".split())


def folder(state: Path) -> Path:
    return state / "journal"


def append(state: Path, text: str, at: datetime, source: str = "text", entry_id: str = "") -> dict:
    """Appends under a lock. The same entry_id is never written twice (a retried message after a crash)."""
    d = folder(state)
    d.mkdir(parents=True, exist_ok=True)
    entry = {"id": entry_id, "at": at.strftime(FMT), "text": text.strip(), "source": source}
    path = d / f"{at:%Y-%m}.jsonl"
    with open(d / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if entry_id and any(e.get("id") == entry_id for e in read_file(path)):
            return entry
        with open(path, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_file(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def entries(state: Path, since: datetime | None = None, until: datetime | None = None) -> list[dict]:
    """Entries in time order, optionally between two local times."""
    out = []
    for path in sorted(folder(state).glob("*.jsonl")):
        if since and path.stem < since.strftime("%Y-%m"):
            continue
        out += read_file(path)
    lo, hi = since.strftime(FMT) if since else "", until.strftime(FMT) if until else "9999"
    return sorted((e for e in out if lo <= e.get("at", "") < hi), key=lambda e: e["at"])


def words(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return {w for w in re.findall(r"[a-z0-9]+", plain) if len(w) >= 3 and w not in STOP}


def search(state: Path, question: str, now: datetime, days: int = 365, limit: int = 60) -> list[dict]:
    """The entries that share the most words with the question (newest first on ties). With no match at all, the
    most recent ones, so a vague question ("¿qué hice esta semana?") still gets context."""
    pool = entries(state, since=now - timedelta(days=days))
    q = words(question)
    scored = [(len(q & words(e["text"])), e["at"], e) for e in pool]
    hits = [x for x in scored if x[0] > 0]
    chosen = sorted(hits, key=lambda x: (x[0], x[1]), reverse=True)[:limit] if hits else scored[-limit:]
    return sorted((x[2] for x in chosen), key=lambda e: e["at"])


def as_context(items: list[dict], max_chars: int = 60_000) -> str:
    lines, total = [], 0
    for e in reversed(items):   # newest kept when the budget runs out
        line = f"[{e['at'].replace('T', ' ')}] {e['text']}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(reversed(lines))
