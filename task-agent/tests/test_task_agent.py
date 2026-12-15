import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import task_pass  # noqa: E402
from task_schedule import Schedule, ScheduleError  # noqa: E402

from agentkit import Agent, FileOutbox, Jobs  # noqa: E402

BOG = ZoneInfo("America/Bogota")


def at(y, mo, d, h=0, mi=0, tz=BOG):
    return datetime(y, mo, d, h, mi, tzinfo=tz)


# ---------- schedules ----------

def test_parse_errors():
    for bad in ["", "hourly", "daily 25:00", "weekly funday 09:00", "monthly 32 10:00", "every 0h", "every 2m"]:
        with pytest.raises(ScheduleError):
            Schedule(bad)


def test_daily_waits_for_next_slot_after_first_seen():
    s = Schedule("daily 08:00")
    seen = at(2026, 12, 1, 15).timestamp()           # added in the afternoon
    assert not s.is_due(at(2026, 12, 1, 15, 1), None, seen)
    assert not s.is_due(at(2026, 12, 2, 7, 59), None, seen)
    assert s.is_due(at(2026, 12, 2, 8, 0), None, seen)
    ran = at(2026, 12, 2, 8, 0).timestamp()
    assert not s.is_due(at(2026, 12, 2, 20), ran, seen)


def test_missed_runs_run_once():
    s = Schedule("daily 08:00")
    seen = at(2026, 11, 1).timestamp()
    last = at(2026, 11, 28, 8).timestamp()
    now = at(2026, 12, 1, 12)                        # server was off for 3 days
    assert s.is_due(now, last, seen)
    assert not s.is_due(now, now.timestamp(), seen)  # after that one run, nothing pending


def test_weekdays_and_weekly():
    wd = Schedule("weekdays 07:30")
    seen = at(2026, 11, 1).timestamp()
    sat_ran = at(2026, 12, 4, 7, 30).timestamp()     # Friday 4-dec run
    assert not wd.is_due(at(2026, 12, 6, 10), sat_ran, seen)   # Sunday: nothing new since Friday
    assert wd.is_due(at(2026, 12, 7, 7, 30), sat_ran, seen)    # Monday
    w = Schedule("weekly mon,thu 18:00")
    assert w.latest_slot(at(2026, 12, 5, 12)) == at(2026, 12, 3, 18)   # Saturday -> last Thursday
    assert w.latest_slot(at(2026, 12, 7, 18, 0)) == at(2026, 12, 7, 18)


def test_monthly_clamps_to_last_day():
    m = Schedule("monthly 31 10:00")
    assert m.latest_slot(at(2026, 12, 1, 9)) == at(2026, 11, 30, 10)  # November has 30 days
    assert Schedule("monthly 1 10:00").latest_slot(at(2026, 12, 15)) == at(2026, 12, 1, 10)


def test_every_interval():
    s = Schedule("every 6h")
    seen = at(2026, 12, 1, 0).timestamp()
    assert not s.is_due(at(2026, 12, 1, 5, 59), None, seen)
    assert s.is_due(at(2026, 12, 1, 6), None, seen)
    assert not s.is_due(at(2026, 12, 1, 9), at(2026, 12, 1, 6).timestamp(), seen)


def test_timezone_matters():
    s = Schedule("daily 08:00")
    seen = at(2026, 12, 1, 0, tz=ZoneInfo("UTC")).timestamp()
    utc_now = at(2026, 12, 1, 9, tz=ZoneInfo("UTC"))           # 04:00 in Bogotá
    assert s.is_due(utc_now, None, seen)
    assert not s.is_due(utc_now.astimezone(BOG), None, seen)


# ---------- the pass ----------

TASKS = """
[[task]]
name = "briefing"
schedule = "daily 08:00"
prompt = "weather and news"

[[task]]
name = "weekly"
schedule = "weekly mon 09:00"
prompt = "summary"
tools = ["WebSearch"]

[[task]]
name = "off"
schedule = "daily 08:00"
prompt = "x"
enabled = false

[[task]]
name = "Bad Name"
schedule = "daily 08:00"
prompt = "x"

[[task]]
name = "broken"
schedule = "sometimes"
prompt = "x"
"""


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        'timezone = "America/Bogota"\nlanguage = "Spanish"\n[limits]\nmax_per_pass = 5\nmax_per_day = 10\n')
    (tmp_path / "tasks.toml").write_text(TASKS)
    return Agent(tmp_path)


class FakeRunner:
    def __init__(self, deliver=True):
        self.calls, self.deliver = [], deliver

    def __call__(self, cmd, input, cwd, **kw):
        self.calls.append({"cmd": cmd, "input": input, "cwd": cwd})
        if self.deliver:
            (cwd / "out.md").write_text("report")
            (cwd / "DELIVERY.json").write_text(json.dumps({"text": "Sunny, 24°C", "files": ["out.md"]}))
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"result": "ok", "total_cost_usd": 0.05}),
                                           stderr="")


def setup(agent, deliver=True):
    tasks, errors = task_pass.load_tasks(agent.home / "tasks.toml")
    runner = FakeRunner(deliver)
    jobs_for = lambda tools: Jobs(agent.home / "jobs", allowed_tools=tools, attempts=1, runner=runner)  # noqa: E731
    return tasks, errors, runner, jobs_for


def seen_long_ago(agent, tasks):
    """Tasks known since Tuesday 1-dec noon: the daily 08:00 is due on Wed 2-dec; the Monday weekly is not
    (its last slot, Mon 30-nov, is older) until Mon 7-dec."""
    task_pass.JsonStore(agent.state / "tasks.json").save(
        {"tasks": {t.name: {"since": at(2026, 12, 1, 12).timestamp(), "last_run": None} for t in tasks},
         "days": {}})


def test_missed_slot_before_last_run_counts_once(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    task_pass.JsonStore(agent.state / "tasks.json").save(
        {"tasks": {t.name: {"since": at(2026, 1, 1).timestamp(), "last_run": None} for t in tasks}, "days": {}})
    box = FileOutbox(tmp_path / "o")
    report = task_pass.run(agent, tasks, jobs_for, box, "me", now=at(2026, 12, 2, 8, 1).timestamp())
    assert report["ran"] == ["briefing", "weekly"]     # Monday's weekly was missed: runs once now
    assert task_pass.run(agent, tasks, jobs_for, box, "me", now=at(2026, 12, 2, 8, 2).timestamp())["ran"] == []


def test_load_tasks_reports_bad_ones(agent):
    tasks, errors, _, _ = setup(agent)
    assert [t.name for t in tasks] == ["briefing", "weekly", "off"]
    assert len(errors) == 2


def test_due_task_runs_and_delivers(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    box = FileOutbox(tmp_path / "out")
    now = at(2026, 12, 2, 8, 1).timestamp()                      # Wednesday 08:01
    report = task_pass.run(agent, tasks, jobs_for, box, "me", now=now)
    assert report["ran"] == ["briefing"] and report["due"] == ["briefing"]   # weekly isn't due, "off" is disabled
    [sent] = box.sent()
    assert "Sunny" in sent["text"] and sent["files"][0].endswith("out.md")
    task_md = runner.calls[0]["input"]
    assert "weather and news" in task_md and "America/Bogota" in task_md and "Spanish" in task_md
    st = task_pass.JsonStore(agent.state / "tasks.json").load()
    assert st["tasks"]["briefing"]["last_state"] == "done" and st["tasks"]["briefing"]["last_usd"] == 0.05
    # The next minute: already ran
    assert task_pass.run(agent, tasks, jobs_for, box, "me", now=now + 60)["ran"] == []


def test_task_tools_reach_claude(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me", now=at(2026, 12, 7, 9, 5).timestamp())
    weekly = next(c for c in runner.calls if "summary" in c["input"])
    assert weekly["cmd"][weekly["cmd"].index("--allowedTools") + 1] == "WebSearch"


def test_new_task_does_not_run_for_past_slots(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    report = task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me",
                           now=at(2026, 12, 2, 15).timestamp())
    assert report["ran"] == [] and runner.calls == []


def test_switches(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    now = at(2026, 12, 2, 8, 1).timestamp()
    (agent.state / "task-briefing-off").touch()
    report = task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me", now=now)
    assert report["skipped"] == ["briefing: switched off"] and runner.calls == []
    (agent.state / "task-briefing-off").unlink()
    (agent.state / "tasks-off").touch()
    assert task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me", now=now)["due"] == []


def test_dry_run_runs_nothing_and_changes_nothing(agent, tmp_path, capsys):
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    (agent.state / "dry-run").touch()
    before = (agent.state / "tasks.json").read_text()
    report = task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me",
                           now=at(2026, 12, 2, 8, 1).timestamp())
    assert report["ran"] == ["briefing"] and runner.calls == []
    assert "would run briefing" in capsys.readouterr().out
    assert (agent.state / "tasks.json").read_text() == before


def test_failure_notice(agent, tmp_path):
    tasks, _, _, jobs_for = setup(agent, deliver=False)
    seen_long_ago(agent, tasks)
    box = FileOutbox(tmp_path / "o")
    report = task_pass.run(agent, tasks, jobs_for, box, "me", now=at(2026, 12, 2, 8, 1).timestamp())
    assert report["failed"] == ["briefing"]
    assert box.sent()[0]["text"].startswith("⚠️ Task briefing failed")
    st = task_pass.JsonStore(agent.state / "tasks.json").load()["tasks"]["briefing"]
    assert st["last_state"] == "failed" and st["last_run"]   # not relaunched every minute


def test_daily_cap_and_pass_cap(agent, tmp_path):
    agent.config["limits"] = {"max_per_pass": 1, "max_per_day": 1}
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    box = FileOutbox(tmp_path / "o")
    monday = at(2026, 12, 7, 9, 5).timestamp()                 # both briefing and weekly are due
    r1 = task_pass.run(agent, tasks, jobs_for, box, "me", now=monday)
    assert r1["ran"] == ["briefing"] and r1["skipped"] == ["weekly: cap reached"]
    r2 = task_pass.run(agent, tasks, jobs_for, box, "me", now=monday + 60)
    assert r2["ran"] == [] and r2["skipped"] == ["weekly: cap reached"]       # daily cap
    r3 = task_pass.run(agent, tasks, jobs_for, box, "me", now=at(2026, 12, 8, 7).timestamp())
    assert r3["ran"] == ["weekly"]                                             # next day, still due once


def test_run_one_now_ignores_schedule_but_not_switches(agent, tmp_path):
    tasks, _, runner, jobs_for = setup(agent)
    box = FileOutbox(tmp_path / "o")
    now = at(2026, 12, 2, 15).timestamp()
    assert task_pass.run(agent, tasks, jobs_for, box, "me", now=now, only="weekly")["ran"] == ["weekly"]
    assert task_pass.run(agent, tasks, jobs_for, box, "me", now=now, only="nope")["skipped"] == ["nope: no such task"]
    (agent.state / "task-weekly-off").touch()
    assert task_pass.run(agent, tasks, jobs_for, box, "me", now=now, only="weekly")["ran"] == []


def test_list(agent):
    tasks, _, _, _ = setup(agent)
    text = task_pass.describe(agent, tasks)
    assert "briefing: daily 08:00 · last run never" in text and "off (disabled)" in text


def test_example_tasks_file_is_valid():
    tasks, errors = task_pass.load_tasks(AGENT_DIR / "tasks.toml")
    assert errors == [] and len(tasks) >= 3


# ---------- memory between runs, quiet runs, budget, cleanup ----------

class NotesRunner(FakeRunner):
    """Writes NOTES.md with a counter; reports only the first time (later runs are quiet)."""

    def __call__(self, cmd, input, cwd, **kw):
        self.calls.append({"cmd": cmd, "input": input, "cwd": cwd})
        prev = (cwd / "PREVIOUS_NOTES.md").read_text() if (cwd / "PREVIOUS_NOTES.md").exists() else ""
        n = int(prev.split("=")[1]) if prev else 0
        (cwd / "NOTES.md").write_text(f"runs={n + 1}")
        (cwd / "DELIVERY.json").write_text(json.dumps({"text": "" if prev else "TRM 3.950", "files": []}))
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"total_cost_usd": 0.05}), stderr="")


def test_notes_carry_over_and_quiet_runs_send_nothing(agent, tmp_path):
    tasks, _, _, _ = setup(agent)
    runner = NotesRunner()
    jobs_for = lambda tools: Jobs(agent.home / "jobs", allowed_tools=tools, attempts=1, runner=runner)  # noqa: E731
    seen_long_ago(agent, tasks)
    box = FileOutbox(tmp_path / "o")
    briefing = [t for t in tasks if t.name == "briefing"]
    r1 = task_pass.run(agent, briefing, jobs_for, box, "me", now=at(2026, 12, 2, 8, 1).timestamp())
    assert r1["ran"] == ["briefing"] and [m["text"] for m in box.sent()] == ["🗓 briefing\n\nTRM 3.950"]
    assert "PREVIOUS_NOTES.md" in runner.calls[0]["input"]           # the job is told about its memory
    r2 = task_pass.run(agent, briefing, jobs_for, box, "me", now=at(2026, 12, 3, 8, 1).timestamp())
    assert r2["quiet"] == ["briefing"] and r2["ran"] == [] and len(box.sent()) == 1   # nothing new: no message
    assert (runner.calls[1]["cwd"] / "PREVIOUS_NOTES.md").read_text() == "runs=1"
    assert (agent.state / "notes" / "briefing.md").read_text() == "runs=2"


def test_huge_or_linked_notes_are_not_kept(tmp_path):
    job, notes = tmp_path / "job", tmp_path / "state" / "notes" / "t.md"
    job.mkdir()
    (job / "NOTES.md").write_text("x" * (task_pass.NOTES_MAX_BYTES + 1))
    task_pass.keep_notes(job, notes)
    assert not notes.exists()
    (job / "NOTES.md").unlink()
    (tmp_path / "secret").write_text("outside")
    (job / "NOTES.md").symlink_to(tmp_path / "secret")
    task_pass.keep_notes(job, notes)
    assert not notes.exists()


def test_daily_budget_in_dollars(agent, tmp_path):
    agent.config["limits"] = {"max_per_pass": 5, "max_per_day": 10, "max_usd_per_day": 0.05}
    tasks, _, runner, jobs_for = setup(agent)
    seen_long_ago(agent, tasks)
    monday = at(2026, 12, 7, 9, 5).timestamp()                 # briefing and weekly both due; each costs $0.05
    r = task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me", now=monday)
    assert r["ran"] == ["briefing"] and r["skipped"] == ["weekly: budget reached"]
    assert task_pass.JsonStore(agent.state / "tasks.json").load()["usd"] == {"2026-12-07": 0.05}
    r = task_pass.run(agent, tasks, jobs_for, FileOutbox(tmp_path / "o"), "me", now=at(2026, 12, 8, 7).timestamp())
    assert r["ran"] == ["weekly"]                               # a new day, a new budget


def test_old_finished_jobs_are_cleaned(tmp_path):
    import os
    root = tmp_path / "jobs"
    now = 2_000_000_000
    for name, state, age_days in [("old-done", "done", 40), ("old-failed", "failed", 40), ("old-running", "running", 40),
                                  ("new-done", "done", 1)]:
        (root / name).mkdir(parents=True)
        st = root / name / "status.json"
        st.write_text(json.dumps({"state": state}))
        os.utime(st, (now - age_days * 86400,) * 2)
    (root / "not-a-job").mkdir()
    assert task_pass.clean_jobs(root, 30, now) == 2
    assert sorted(p.name for p in root.iterdir()) == ["new-done", "not-a-job", "old-running"]
