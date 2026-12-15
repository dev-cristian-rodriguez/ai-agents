import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import remi_agenda  # noqa: E402
import remi_due  # noqa: E402
import remi_inbox  # noqa: E402
import remi_store as rs  # noqa: E402

from agentkit import Agent, FileInbox, JsonStore, LLMError  # noqa: E402


class ListOutbox:
    """Keeps send order exactly (agentkit's FileOutbox orders by millisecond, ties are random)."""

    def __init__(self):
        self.messages = []

    def send(self, chat, text, reply_to=None, files=()):
        self.messages.append({"chat": chat, "text": text})
        return str(len(self.messages))

    def sent(self):
        return list(self.messages)

BOG = ZoneInfo("America/Bogota")
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=BOG)  # Tuesday


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def json(self, system, prompt, schema, max_tokens=4000):
        self.calls.append((system, prompt))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"action": "add", "items": [], "text": "", "due": "", "repeat": "none", "reply": "", **a}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('[remi]\ntimezone = "America/Bogota"\nui_language = "es"\n')
    return Agent(tmp_path)


@pytest.fixture
def io(tmp_path):
    return tmp_path / "in", ListOutbox()


def say(inbox_dir, *texts):
    for i, t in enumerate(texts):
        FileInbox.drop(inbox_dir, id=f"m{i}-{abs(hash(t))}", sender="me", text=t)


def store(agent):
    return JsonStore(agent.state / "reminders.json", rs.default())


def seed(agent, *items):
    data = rs.default()
    for text, due, repeat in items:
        rs.add(data, text, datetime.strptime(due, rs.FMT), repeat)
    store(agent).save(data)
    return data


def last(out):
    return out.sent()[-1]["text"]


def test_commands_without_model(agent, io):
    inbox_dir, out = io
    seed(agent, ("pagar luz", "2026-12-05T09:00", "none"), ("basura", "2026-12-07T08:00", "weekly"))
    llm = FakeLLM([])
    say(inbox_dir, "/list")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert "1. pagar luz" in last(out) and "cada semana" in last(out)
    say(inbox_dir, "/done 1")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert "Hecho: pagar luz" in last(out)
    say(inbox_dir, "/cancel 2")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert "Borrado: basura" in last(out)
    say(inbox_dir, "/done 99")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert "No encuentro el recordatorio 99" in last(out)
    say(inbox_dir, "/help")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert "/list" in last(out)
    assert llm.calls == []
    assert [r["state"] for r in store(agent).load()["items"]] == ["done", "cancelled"]


def test_done_on_repeating_keeps_it(agent, io):
    inbox_dir, out = io
    seed(agent, ("gym", "2026-12-01T07:00", "daily"))
    say(inbox_dir, "/done 1")
    remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([]), out, "me", NOW)
    assert "próximo" in last(out)
    assert store(agent).load()["items"][0]["state"] == "pending"


def test_natural_language_add(agent, io):
    inbox_dir, out = io
    llm = FakeLLM([{"text": "pagar la luz", "due": "2026-12-05T09:00", "reply": "Te recuerdo pagar la luz el 5 a las 9"}])
    say(inbox_dir, "recuérdame pagar la luz el 5 a las 9")
    rep = remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert rep["added"] == 1
    assert last(out) == "✅ Te recuerdo pagar la luz el 5 a las 9 (id 1)"
    [r] = store(agent).load()["items"]
    assert r["due"] == "2026-12-05T09:00" and r["repeat"] == "none" and r["day"] == 5
    system, prompt = llm.calls[0]
    assert "2026-12-01T10:00" in system and "America/Bogota" in system and prompt.startswith("recuérdame")


def test_due_with_timezone_offset_is_converted(agent, io):
    inbox_dir, out = io
    llm = FakeLLM([{"text": "llamar", "due": "2026-12-01T17:00:00+00:00", "reply": "ok"}])
    say(inbox_dir, "a las 12 llamar")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert store(agent).load()["items"][0]["due"] == "2026-12-01T12:00"  # UTC-5


@pytest.mark.parametrize("answer", [
    {"due": "2026-11-30T09:00", "text": "ayer"},     # past
    {"due": "el viernes", "text": "algo"},            # unreadable
    {"due": "2026-12-01T10:00", "text": "ya"},        # exactly now
])
def test_bad_date_asks_again(agent, io, answer):
    inbox_dir, out = io
    say(inbox_dir, "algo")
    rep = remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([answer]), out, "me", NOW)
    assert rep["added"] == 0 and "fecha" in last(out)
    assert store(agent).load()["items"] == []


def test_unclear_and_model_error(agent, io):
    inbox_dir, out = io
    say(inbox_dir, "hola")
    remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([{"action": "unclear"}]), out, "me", NOW)
    assert "No entendí" in last(out)
    say(inbox_dir, "mañana gym")
    rep = remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([LLMError("down")]), out, "me", NOW)
    assert rep["errors"] == 1 and "inténtalo" in last(out)


def test_inbox_switches_and_dry_run(agent, io):
    inbox_dir, out = io
    say(inbox_dir, "mañana gym")
    (agent.state / "inbox-off").touch()
    assert remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([]), out, "me", NOW)["messages"] == 0
    (agent.state / "inbox-off").unlink()
    (agent.state / "dry-run").touch()
    llm = FakeLLM([{"text": "gym", "due": "2026-12-02T07:00", "reply": "ok"}])
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert store(agent).load()["items"] == []
    assert len(FileInbox(inbox_dir).fetch()) == 1  # not acknowledged in dry run


def test_due_sends_and_reschedules(agent, io):
    _, out = io
    seed(agent,
         ("one-off", "2026-12-01T09:55", "none"),
         ("daily", "2026-12-01T09:58", "daily"),
         ("later", "2026-12-01T11:00", "none"))
    rep = remi_due.run(agent, out, "me", NOW)
    assert rep == {"sent": 2, "late": 0, "nudged": 0, "heads_up": 0, "errors": 0}
    assert [m["text"] for m in out.sent()] == ["⏰ one-off", "⏰ daily"]
    items = store(agent).load()["items"]
    assert items[0]["state"] == "sent"
    assert items[1]["due"] == "2026-12-02T09:58" and items[1]["state"] == "pending"
    assert items[2]["state"] == "pending"
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 0  # nothing twice


def test_late_once_no_burst(agent, io):
    _, out = io
    seed(agent, ("basura", "2026-11-17T08:00", "weekly"))  # server off for two weeks
    rep = remi_due.run(agent, out, "me", NOW)
    assert rep["late"] == 1 and len(out.sent()) == 1 and "tarde" in last(out)
    assert store(agent).load()["items"][0]["due"] == "2026-12-08T08:00"
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 0


def test_repeat_rules():
    d = datetime(2026, 1, 31, 9, 0)
    assert rs.step(d, "monthly", 31) == datetime(2026, 2, 28, 9, 0)
    assert rs.step(datetime(2026, 2, 28, 9, 0), "monthly", 31) == datetime(2026, 3, 31, 9, 0)
    assert rs.step(datetime(2026, 12, 31, 9, 0), "monthly", 31) == datetime(2027, 1, 31, 9, 0)
    assert rs.step(datetime(2026, 12, 4, 8, 0), "weekdays", 4) == datetime(2026, 12, 7, 8, 0)  # Fri -> Mon
    assert rs.step(datetime(2026, 12, 1, 8, 0), "weekly", 1) == datetime(2026, 12, 8, 8, 0)
    assert rs.next_after("2026-11-30T08:00", "daily", 30, datetime(2026, 12, 1, 10, 0)) == "2026-12-02T08:00"


def test_nudge_once(agent, io):
    _, out = io
    agent.config["remi"]["nudge_after_min"] = 30
    seed(agent, ("pastilla", "2026-12-01T09:59", "none"))
    remi_due.run(agent, out, "me", NOW)
    remi_due.run(agent, out, "me", datetime(2026, 12, 1, 10, 20, tzinfo=BOG))
    assert len(out.sent()) == 1
    rep = remi_due.run(agent, out, "me", datetime(2026, 12, 1, 10, 31, tzinfo=BOG))
    assert rep["nudged"] == 1 and "/done 1" in last(out)
    assert remi_due.run(agent, out, "me", datetime(2026, 12, 1, 11, 31, tzinfo=BOG))["nudged"] == 0


def test_due_switches_and_dry_run(agent, io):
    _, out = io
    seed(agent, ("x", "2026-12-01T09:59", "none"))
    (agent.state / "due-off").touch()
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 0
    (agent.state / "due-off").unlink()
    (agent.state / "stop-all").touch()
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 0
    (agent.state / "stop-all").unlink()
    (agent.state / "dry-run").touch()
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 1
    assert store(agent).load()["items"][0]["state"] == "pending"  # nothing saved


def test_now_in_utc_is_read_in_owner_timezone(agent, io):
    _, out = io
    seed(agent, ("x", "2026-12-01T09:59", "none"))
    utc_now = datetime(2026, 12, 1, 15, 0, tzinfo=ZoneInfo("UTC"))  # = 10:00 Bogotá
    assert remi_due.run(agent, out, "me", utc_now)["late"] == 0


def test_agenda(agent, io):
    _, out = io
    seed(agent, ("gym", "2026-12-01T18:00", "daily"), ("luz", "2026-12-05T09:00", "none"))
    text = remi_agenda.run(agent, out, "me", NOW)
    assert "18:00 gym" in text and "luz" not in text
    (agent.state / "agenda-off").touch()
    assert remi_agenda.run(agent, out, "me", NOW) is None
    (agent.state / "agenda-off").unlink()
    store(agent).save(rs.default())
    assert remi_agenda.build(agent, NOW).startswith("🗓️ Hoy no")


def test_reminder_added_while_due_pass_runs_is_not_lost(agent, io):
    # Before: inbox loaded the file, waited on the model, then saved its old copy over the due pass's changes
    # (or the due pass saved over a reminder the inbox had just confirmed).
    inbox_dir, out = io
    seed(agent, ("pastilla", "2026-12-01T09:59", "none"))

    class DueRunsDuringModelCall(FakeLLM):
        def json(self, *a, **kw):
            remi_due.run(agent, ListOutbox(), "me", NOW)   # the every-minute pass fires meanwhile
            return super().json(*a, **kw)

    say(inbox_dir, "mañana gym")
    llm = DueRunsDuringModelCall([{"text": "gym", "due": "2026-12-02T07:00", "reply": "ok"}])
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    items = store(agent).load()["items"]
    assert [(r["text"], r["state"]) for r in items] == [("pastilla", "sent"), ("gym", "pending")]
    assert remi_due.run(agent, out, "me", NOW)["sent"] == 0   # the pill is not sent again


def test_failed_send_keeps_the_ones_already_sent(agent, io):
    _, out = io
    seed(agent, ("uno", "2026-12-01T09:55", "none"), ("dos", "2026-12-01T09:56", "none"),
         ("tres", "2026-12-01T09:57", "none"))

    class Flaky(ListOutbox):
        def send(self, chat, text, reply_to=None, files=()):
            if "dos" in text:
                raise RuntimeError("telegram down")
            return super().send(chat, text)

    flaky = Flaky()
    with pytest.raises(RuntimeError):
        remi_due.run(agent, flaky, "me", NOW)
    assert [m["text"] for m in flaky.sent()] == ["⏰ uno", "⏰ tres"]   # one failure doesn't stop the rest
    assert [r["state"] for r in store(agent).load()["items"]] == ["sent", "pending", "sent"]
    rep = remi_due.run(agent, out, "me", NOW)
    assert [m["text"] for m in out.sent()] == ["⏰ dos"] and rep["late"] == 0


def test_message_handled_but_not_acked_is_not_added_twice(agent, io):
    inbox_dir, out = io

    class NoAck(FileInbox):
        def ack(self, msg):   # the pass dies between saving and the Telegram ack
            pass

    say(inbox_dir, "mañana gym")
    llm = FakeLLM([{"text": "gym", "due": "2026-12-02T07:00", "reply": "Te recuerdo ir al gym"}])
    remi_inbox.run(agent, NoAck(inbox_dir), llm, out, "me", NOW)
    remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([]), out, "me", NOW)   # no model call the second time
    assert len(store(agent).load()["items"]) == 1
    assert [m["text"] for m in out.sent()] == ["✅ Te recuerdo ir al gym (id 1)"] * 2
    assert FileInbox(inbox_dir).fetch() == []


def test_yearly_and_biweekly_steps():
    assert rs.step(datetime(2026, 3, 14, 9, 0), "yearly", 14) == datetime(2027, 3, 14, 9, 0)
    assert rs.step(datetime(2028, 2, 29, 9, 0), "yearly", 29) == datetime(2029, 2, 28, 9, 0)   # no Feb 29
    assert rs.step(datetime(2031, 2, 28, 9, 0), "yearly", 29) == datetime(2032, 2, 29, 9, 0)   # back in a leap year
    assert rs.step(datetime(2026, 12, 1, 8, 0), "biweekly", 1) == datetime(2026, 12, 15, 8, 0)


def test_birthday_gets_a_heads_up_the_day_before_then_the_reminder(agent, io):
    inbox_dir, out = io
    llm = FakeLLM([{"text": "Cumpleaños de Ana", "due": "2026-12-03T09:00", "repeat": "yearly", "reply": "ok"}])
    say(inbox_dir, "el cumpleaños de Ana es el 3 de diciembre")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert last(out) == "✅ ok (id 1)" and store(agent).load()["items"][0]["repeat"] == "yearly"
    assert remi_due.run(agent, out, "me", NOW)["heads_up"] == 0   # Dec 1: still 2 days away
    day_before = datetime(2026, 12, 2, 9, 0, tzinfo=BOG)
    assert remi_due.run(agent, out, "me", day_before)["heads_up"] == 1
    assert last(out).startswith("📅 Mañana: Cumpleaños de Ana")
    assert remi_due.run(agent, out, "me", day_before)["heads_up"] == 0   # once
    rep = remi_due.run(agent, out, "me", datetime(2026, 12, 3, 9, 0, tzinfo=BOG))
    assert rep["sent"] == 1 and last(out) == "⏰ Cumpleaños de Ana"
    assert store(agent).load()["items"][0]["due"] == "2027-12-03T09:00"


def test_birthday_added_the_day_before_gets_no_extra_heads_up(agent, io):
    inbox_dir, out = io
    llm = FakeLLM([{"text": "Cumple de Leo", "due": "2026-12-02T09:00", "repeat": "yearly", "reply": "ok"}])
    say(inbox_dir, "mañana es el cumple de Leo")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert remi_due.run(agent, out, "me", NOW)["heads_up"] == 0


def test_shopping_list_commands(agent, io):
    inbox_dir, out = io
    llm = FakeLLM([])
    for text in ("/compra leche, huevos y pan", "/compra Leche, café", "/ya 2", "/ya té", "/compras"):
        say(inbox_dir, text)
        remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    texts = [m["text"] for m in out.sent()]
    assert texts[0].startswith("🛒 Agregado: leche, huevos, pan")
    assert texts[1].startswith("🛒 Agregado: café")           # "Leche" was already there
    assert texts[2] == "✔️ Quitado: huevos"
    assert "No está en la lista: té" in texts[3]
    assert texts[4] == "🛒 Lista:\n1. leche\n2. pan\n3. café"
    say(inbox_dir, "/vaciar")
    remi_inbox.run(agent, FileInbox(inbox_dir), llm, out, "me", NOW)
    assert store(agent).load()["shopping"] == [] and llm.calls == []


def test_shopping_list_from_plain_words(agent, io):
    inbox_dir, out = io
    say(inbox_dir, "agrega leche y pan integral a la lista")
    rep = remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([{"action": "list_add", "items": ["leche", "pan integral"]}]),
                         out, "me", NOW)
    assert rep["listed"] == 1 and store(agent).load()["shopping"] == ["leche", "pan integral"]
    assert store(agent).load()["items"] == []


def test_snooze(agent, io):
    inbox_dir, out = io
    seed(agent, ("llamar a Juan", "2026-12-01T09:59", "none"))
    remi_due.run(agent, out, "me", NOW)                 # sent at 10:00
    say(inbox_dir, "/snooze 1 2h")
    remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([]), out, "me", NOW)
    assert last(out).startswith("😴") and "12:00" in last(out)
    r = store(agent).load()["items"][0]
    assert r["state"] == "pending" and r["due"] == "2026-12-01T12:00"
    say(inbox_dir, "/snooze 1 mañana")
    remi_inbox.run(agent, FileInbox(inbox_dir), FakeLLM([]), out, "me", NOW)
    assert "30m, 2h o 1d" in last(out)
    assert rs.parse_duration("45d") is None and rs.parse_duration("30m") is not None


def test_finished_reminders_are_purged_pending_never(agent, io):
    _, out = io
    data = rs.default()
    for i in range(rs.KEEP_CLOSED + 5):
        rs.add(data, f"old {i}", datetime(2026, 11, 1, 9, 0), "none")["state"] = "done"
    rs.add(data, "future", datetime(2027, 1, 1, 9, 0), "none")
    store(agent).save(data)
    remi_due.run(agent, out, "me", NOW)
    items = store(agent).load()["items"]
    assert len(items) == rs.KEEP_CLOSED + 1 and items[-1]["text"] == "future" and items[0]["text"] == "old 5"
