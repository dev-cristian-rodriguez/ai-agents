#!/usr/bin/env python3
"""Task pass (timer, every minute): run the tasks from tasks.toml that are due, and send you the results.

    tasks.toml ─► due? (task_schedule) ─► job: Claude Code in jobs/<id>/ (TASK.md -> DELIVERY.json)
                                       ─► result on Telegram (text + files)   ─► failure: short notice

Switches (state/): tasks-off (everything), task-<name>-off (one task), stop-all, dry-run (prints what would run,
runs nothing, changes nothing).
Caps (config.toml [limits]): max_per_pass, max_per_day, max_usd_per_day (optional).

Memory between runs: each task keeps state/notes/<name>.md. The job gets it as PREVIOUS_NOTES.md and writes NOTES.md
for next time (last price, last rate, what was already reported). A job that has nothing to report (a task that says
"tell me only if...") writes an empty DELIVERY text: no message is sent.
Old job folders (done or failed) are deleted after [jobs] keep_days (30).

    python3 pipeline/task_pass.py              normal pass
    python3 pipeline/task_pass.py --run NAME   run one task now (ignores its schedule and the caps; respects switches)
    python3 pipeline/task_pass.py --list       show tasks, schedules and last runs
"""
import argparse
import json
import re
import shutil
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

from agentkit import Agent, DryRunOutbox, Jobs, JsonStore, guarded, single_run, telegram_alert  # noqa: E402
from agentkit.jobs import DEFAULT_TOOLS  # noqa: E402
from task_schedule import Schedule, ScheduleError  # noqa: E402

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CONTEXT = """# {title}

{prompt}

---
Context: today is {today} ({tz}). Write the result in {language}, short enough to read on a phone
(plain text, no tables). Lead with what matters; skip filler.

Memory between runs: PREVIOUS_NOTES.md, if it is in this folder, is what you noted the last time this task ran.
Before you finish, write NOTES.md with what the next run should know (values you found, what you already reported),
in a few lines.
If the task says to tell me only when something happens and nothing did, write DELIVERY.json with "text": "" and no
files: then I get no message.
"""
NOTES_MAX_BYTES = 20_000


class Task:
    def __init__(self, raw: dict):
        self.name = str(raw.get("name", ""))
        if not NAME_RE.match(self.name):
            raise ScheduleError(f"task name {self.name!r}: use lowercase letters, digits and dashes")
        self.title = raw.get("title") or self.name
        self.prompt = str(raw.get("prompt", "")).strip()
        if not self.prompt:
            raise ScheduleError(f"task {self.name}: prompt is empty")
        self.schedule = Schedule(str(raw.get("schedule", "")))
        self.tools = tuple(raw.get("tools") or DEFAULT_TOOLS)
        self.enabled = bool(raw.get("enabled", True))


def load_tasks(path: Path) -> tuple[list[Task], list[str]]:
    """Valid tasks and the errors of the invalid ones (a typo in one task never stops the others)."""
    if not path.exists():
        return [], [f"{path} not found"]
    tasks, errors, seen = [], [], set()
    for raw in tomllib.loads(path.read_text()).get("task", []):
        try:
            t = Task(raw)
        except ScheduleError as e:
            errors.append(str(e))
            continue
        if t.name in seen:
            errors.append(f"duplicate task name {t.name!r}")
            continue
        seen.add(t.name)
        tasks.append(t)
    return tasks, errors


def job_cost(job_dir: Path) -> float:
    try:
        st = json.loads((job_dir / "status.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return 0.0
    return round(sum(a.get("usd") or 0 for a in st.get("attempts", [])), 4)


def run(agent: Agent, tasks: list[Task], jobs_for, notifier, chat: str, now: float | None = None,
        only: str | None = None) -> dict:
    """jobs_for(tools) -> agentkit.Jobs. Returns what happened in this pass."""
    now = now or time.time()
    sw = agent.switches
    report = {"due": [], "ran": [], "failed": [], "skipped": [], "quiet": []}
    if sw.is_off("tasks"):
        return report
    tz = ZoneInfo(agent.get("timezone", "UTC"))
    local = datetime.fromtimestamp(now, tz)
    store = JsonStore(agent.state / "tasks.json", {"tasks": {}, "days": {}})
    data = store.load()
    today = local.date().isoformat()

    # Every task gets a "since" the first time it is seen: no surprise runs for slots before it existed.
    for t in tasks:
        data["tasks"].setdefault(t.name, {"since": now, "last_run": None})
    if not sw.dry_run:
        store.save(data)

    if only:
        due = [t for t in tasks if t.name == only]
        if not due:
            report["skipped"].append(f"{only}: no such task")
    else:
        due = [t for t in tasks if t.enabled and t.schedule.is_due(
            local, data["tasks"][t.name]["last_run"], data["tasks"][t.name]["since"])]
    max_pass = agent.get("limits.max_per_pass", 2)
    max_day = agent.get("limits.max_per_day", 10)
    max_usd = agent.get("limits.max_usd_per_day")
    for t in due:
        report["due"].append(t.name)
        if sw.is_off(f"task-{t.name}"):
            report["skipped"].append(f"{t.name}: switched off")
            continue
        if not only and (len(report["ran"]) + len(report["failed"]) >= max_pass
                         or data["days"].get(today, 0) >= max_day):
            report["skipped"].append(f"{t.name}: cap reached")  # stays due: runs on a later pass
            continue
        if not only and max_usd is not None and data.get("usd", {}).get(today, 0) >= max_usd:
            report["skipped"].append(f"{t.name}: budget reached")   # also stays due
            continue
        if sw.dry_run:
            print(f"[dry-run] would run {t.name} ({t.schedule.spec}) with tools {', '.join(t.tools)}")
            report["ran"].append(t.name)
            continue
        # Recorded before running: a job killed halfway is not relaunched every minute.
        entry = data["tasks"][t.name]
        entry.update(last_run=now, last_state="running")
        data["days"] = {d: n for d, n in data["days"].items() if d >= today} | {today: data["days"].get(today, 0) + 1}
        store.save(data)

        jobs = jobs_for(t.tools)
        d = jobs.create(t.title, CONTEXT.format(
            title=t.title, prompt=t.prompt, today=local.strftime("%A %Y-%m-%d %H:%M"), tz=tz.key,
            language=agent.get("language", "English")), meta={"task": t.name})
        notes = agent.state / "notes" / f"{t.name}.md"
        if notes.is_file():
            (d / "PREVIOUS_NOTES.md").write_text(notes.read_text())
        delivery = jobs.run(d)
        keep_notes(d, notes)
        usd = job_cost(d)
        entry.update(last_state="done" if delivery else "failed", last_job=d.name, last_usd=usd)
        data["usd"] = {k: v for k, v in data.get("usd", {}).items() if k >= today} | {
            today: round(data.get("usd", {}).get(today, 0) + usd, 4)}
        if delivery and not delivery["text"] and not delivery["files"]:
            report["quiet"].append(t.name)   # nothing to report this time, as the task asked
        elif delivery:
            notifier.send(chat, f"🗓 {t.title}\n\n{delivery['text']}", files=tuple(delivery["files"]))
            report["ran"].append(t.name)
        else:
            notifier.send(chat, f"⚠️ Task {t.title} failed. Details on the server: jobs/{d.name}/run.log")
            report["failed"].append(t.name)
        store.save(data)
    if not sw.dry_run:
        clean_jobs(agent.home / "jobs", agent.get("jobs.keep_days", 30), now)
    return report


def keep_notes(job_dir: Path, notes: Path) -> None:
    """The job's NOTES.md becomes the task's memory, if it is a plain, small file inside the job folder."""
    src = job_dir / "NOTES.md"
    if src.is_symlink() or not src.is_file() or src.stat().st_size > NOTES_MAX_BYTES:
        return
    notes.parent.mkdir(parents=True, exist_ok=True)
    tmp = notes.with_name(notes.name + ".tmp")
    tmp.write_text(src.read_text(errors="replace"))
    tmp.replace(notes)


def clean_jobs(root: Path, keep_days: float, now: float) -> int:
    """Deletes finished job folders older than keep_days. Never a running one, never anything outside jobs/."""
    if not root.is_dir():
        return 0
    removed = 0
    for d in root.iterdir():
        status = d / "status.json"
        if d.is_symlink() or not d.is_dir() or not status.is_file():
            continue
        try:
            state = json.loads(status.read_text()).get("state")
        except (json.JSONDecodeError, OSError):
            continue
        if state in ("done", "failed") and now - status.stat().st_mtime > keep_days * 86400:
            shutil.rmtree(d)
            removed += 1
    return removed


def describe(agent: Agent, tasks: list[Task]) -> str:
    data = JsonStore(agent.state / "tasks.json", {"tasks": {}}).load()["tasks"]
    tz = ZoneInfo(agent.get("timezone", "UTC"))
    lines = []
    for t in tasks:
        e = data.get(t.name, {})
        last = datetime.fromtimestamp(e["last_run"], tz).strftime("%Y-%m-%d %H:%M") if e.get("last_run") else "never"
        flag = "" if t.enabled else " (disabled)"
        if agent.switches.is_off(f"task-{t.name}"):
            flag += " (switched off)"
        lines.append(f"{t.name}{flag}: {t.schedule.spec} · last run {last} · {e.get('last_state', '-')}")
    return "\n".join(lines) or "no tasks"


def main():
    p = argparse.ArgumentParser(description="Atlas: run due tasks")
    p.add_argument("--run", metavar="NAME", help="run this task now")
    p.add_argument("--list", action="store_true", help="list tasks and last runs")
    args = p.parse_args()
    agent = Agent(AGENT_DIR)
    tasks, errors = load_tasks(agent.home / "tasks.toml")
    for e in errors:
        print(f"tasks.toml: {e}", file=sys.stderr)
    if args.list:
        print(describe(agent, tasks))
        return
    with single_run(agent.state / "task_pass.lock") as mine, guarded(agent, "task-pass", telegram_alert(agent)):
        if not mine:
            return
        if agent.switches.dry_run:
            notifier, chat = DryRunOutbox(), "me"
        else:
            from agentkit.telegram import Telegram
            chat = agent.secret("TELEGRAM_CHAT_ID")
            notifier = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), chat)

        def jobs_for(tools):
            return Jobs(agent.home / "jobs", model=agent.get("llm.model", "claude-opus-5-5"), allowed_tools=tools,
                        attempts=agent.get("jobs.attempts", 2), timeout_s=agent.get("jobs.timeout_s", 1800))

        report = run(agent, tasks, jobs_for, notifier, chat, only=args.run)
        if any(report.values()):
            print(report)


if __name__ == "__main__":
    main()
