import sys
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import relay  # noqa: E402
import transcribe  # noqa: E402

from agentkit import Agent, FileInbox, LLMError, Message  # noqa: E402


class FakeTelegram:
    """Updates in, acks recorded, downloads served from memory."""

    def __init__(self, messages):
        self.messages, self.acked, self.polls = list(messages), [], []

    def fetch(self, poll_s=0):
        self.polls.append(poll_s)
        return [m for m in self.messages if m.id not in self.acked]

    def ack(self, msg):
        self.acked.append(msg.id)

    def download(self, file_id, dest, max_bytes=0):
        dest.write_bytes(b"OggS fake audio")
        return dest


class ListOutbox:
    def __init__(self):
        self.messages = []

    def send(self, chat, text, reply_to=None, files=()):
        self.messages.append(text)


class FakeLLM:
    def __init__(self, routes):
        self.routes, self.calls = list(routes), []

    def json(self, system, prompt, schema, max_tokens=4000):
        self.calls.append(prompt)
        r = self.routes.pop(0)
        if isinstance(r, Exception):
            raise r
        return {"route": r}


def text(i, t):
    return Message(id=str(i), channel="telegram", sender="42", chat="42", text=t)


def voice(i, duration=10, caption=""):
    return Message(id=str(i), channel="telegram", sender="42", chat="42", text=caption,
                   attachments=[{"type": "voice", "file_id": f"F{i}", "duration": duration}])


@pytest.fixture
def home(tmp_path, monkeypatch):
    """relay-agent next to the three agents (only their inbox scripts need to exist)."""
    (tmp_path / "relay-agent").mkdir()
    for name, (_, folder, script) in relay.AGENTS.items():
        f = (tmp_path / "relay-agent" / folder).resolve() / script
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("")
    (tmp_path / "relay-agent" / "config.toml").write_text('[relay]\nui_language = "es"\n')
    monkeypatch.setenv("AGENT_HOME", str(tmp_path / "relay-agent"))
    return tmp_path


def inbox_of(home, agent_folder):
    return FileInbox(home / agent_folder / "state" / "inbox").fetch()


def run(home, messages, routes=(), transcriber=None):
    agent = Agent(home / "relay-agent")
    tg, box, woken, llm = FakeTelegram(messages), ListOutbox(), [], FakeLLM(routes)
    report = relay.run_once(agent, tg, llm, box, "42", transcriber, waker=lambda f, s: woken.append((f.name, s)))
    return report, tg, box, woken, llm


def test_commands_and_links_skip_the_model(home):
    report, tg, box, woken, llm = run(home, [text(1, "/list"), text(2, "/buscar vps"), text(3, "/pila"),
                                             text(4, "mira https://blog.example/x")])
    assert llm.calls == [] and report["routed"] == {"remi": 1, "nota": 1, "lector": 2}
    assert [m.text for m in inbox_of(home, "reminder-agent")] == ["/list"]
    assert [m.text for m in inbox_of(home, "readlater-agent")] == ["/pila", "mira https://blog.example/x"]
    assert ("reminder-agent", "pipeline/remi_inbox.py") in woken and tg.acked == ["1", "2", "3", "4"]
    assert box.messages == []   # the agents answer, not Relay


def test_free_text_is_routed_by_the_model(home):
    report, *_ = run(home, [text(1, "recuérdame pagar la luz el 5"), text(2, "¿qué decidí sobre el VPS?"),
                            text(3, "hoy me sentí bien")], routes=["remi", "ask", "note"])
    assert report["routed"] == {"remi": 1, "nota": 2} and report["fallback"] == 0
    [ask, note] = inbox_of(home, "journal-agent")
    assert ask.meta == {"intent": "ask", "voice": False} and note.meta == {"intent": "save", "voice": False}
    assert inbox_of(home, "reminder-agent")[0].id == "tg1"


def test_model_down_keeps_it_as_a_note(home):
    report, _, box, _, _ = run(home, [text(1, "idea: app de recetas")], routes=[LLMError("down")])
    assert report["fallback"] == 1 and inbox_of(home, "journal-agent")[0].text == "idea: app de recetas"
    assert box.messages == ["(lo guardé como nota)"]


def test_voice_note_is_transcribed_echoed_and_routed(home):
    report, _, box, _, llm = run(home, [voice(1, caption="ojo:")], routes=["remi"],
                                 transcriber=lambda path: "recuérdame llamar a mamá a las 6")
    assert box.messages == ["🎙️ «recuérdame llamar a mamá a las 6»"] and report["voice"] == 1
    [m] = inbox_of(home, "reminder-agent")
    assert m.text == "ojo:\nrecuérdame llamar a mamá a las 6" and m.meta["voice"] is True
    assert llm.calls == ["ojo:\nrecuérdame llamar a mamá a las 6"]


@pytest.mark.parametrize("msg, transcriber, expected", [
    (voice(1), None, "Aún no entiendo notas de voz"),
    (voice(1, duration=600), lambda p: "x", "más de 5 min"),
    (voice(1), lambda p: "", "No escuché nada"),
])
def test_voice_problems_are_told_and_acked(home, msg, transcriber, expected):
    report, tg, box, woken, _ = run(home, [msg], transcriber=transcriber)
    assert expected in box.messages[0] and tg.acked == ["1"] and woken == []


def test_transcriber_crash_is_told(home):
    def broken(path):
        raise transcribe.TranscribeError("model missing")
    _, tg, box, _, _ = run(home, [voice(1)], transcriber=broken)
    assert "No pude transcribir la nota (model missing)" in box.messages[0] and tg.acked == ["1"]


def test_help_unknown_and_missing_agents(home):
    import shutil
    shutil.rmtree(home / "readlater-agent")
    _, _, box, _, _ = run(home, [text(1, "/help"), text(2, "/pila"), text(3, "/xyz")])
    assert box.messages[0].startswith("Escríbeme") and box.messages[1] == "No conozco /pila. /help"
    assert box.messages[2] == "No conozco /xyz. /help"


def test_dropped_but_not_acked_is_not_dropped_twice(home):
    agent = Agent(home / "relay-agent")

    class NoAck(FakeTelegram):
        def ack(self, msg):
            pass
    tg = NoAck([text(1, "/list")])
    relay.run_once(agent, tg, FakeLLM([]), ListOutbox(), "42", waker=lambda f, s: None)
    FileInbox(home / "reminder-agent" / "state" / "inbox").ack(inbox_of(home, "reminder-agent")[0])  # Remi handled it
    relay.run_once(agent, FakeTelegram([text(1, "/list")]), FakeLLM([]), ListOutbox(), "42", waker=lambda f, s: None)
    assert inbox_of(home, "reminder-agent") == []


def test_switch_and_dry_run(home):
    agent = Agent(home / "relay-agent")
    (agent.state / "relay-off").touch()
    assert run(home, [text(1, "/list")])[0]["messages"] == 0
    (agent.state / "relay-off").unlink()
    (agent.state / "dry-run").touch()
    _, tg, _, woken, _ = run(home, [text(1, "/list")])
    assert inbox_of(home, "reminder-agent") == [] and tg.acked == [] and woken == []


def test_command_engine_runs_without_a_shell(tmp_path):
    t = transcribe.Command(f"{sys.executable} -c \"print('hola')\" {{file}}")
    assert t(tmp_path / "a.ogg") == "hola"
    with pytest.raises(ValueError):
        transcribe.Command("whisper --no-file-placeholder")


def test_end_to_end_voice_note_lands_in_the_real_journal(home, monkeypatch):
    """Relay drops it; Nota's own inbox pass (the real code) saves it as a voice note."""
    sys.path.insert(0, str(AGENT_DIR.parent / "journal-agent" / "pipeline"))
    import nota_inbox
    import nota_store
    run(home, [voice(1)], routes=["note"], transcriber=lambda p: "idea: bot para el mercado")
    nota_home = home / "journal-agent"
    (nota_home / "config.toml").write_text('[inbox]\nsource = "relay"\n')
    monkeypatch.setenv("AGENT_HOME", str(nota_home))
    nota = Agent(nota_home)
    box = ListOutbox()
    nota_inbox.run(nota, FileInbox(nota.state / "inbox"), None, box, "42")
    assert box.messages == ["📝🎙️"]
    [e] = nota_store.entries(nota.state)
    assert e["text"] == "idea: bot para el mercado" and e["source"] == "voice" and e["id"] == "tg1"


def test_wake_starts_the_agent_in_the_background(tmp_path):
    import time
    script = tmp_path / "pipeline" / "x_inbox.py"
    script.parent.mkdir()
    script.write_text("from pathlib import Path\nPath('woke').write_text('yes')\n")
    relay.wake(tmp_path, "pipeline/x_inbox.py")
    for _ in range(50):
        if (tmp_path / "woke").exists():
            break
        time.sleep(0.1)
    assert (tmp_path / "woke").read_text() == "yes"   # ran in the agent's folder
