import sys
from datetime import datetime
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import nota_inbox  # noqa: E402
import nota_store as ns  # noqa: E402
import nota_week  # noqa: E402

from agentkit import Agent, FileInbox, LLMError  # noqa: E402

NOW = datetime(2026, 12, 13, 19, 0)   # Sunday, local time


class ListOutbox:
    def __init__(self):
        self.messages = []

    def send(self, chat, text, reply_to=None, files=()):
        self.messages.append(text)
        return str(len(self.messages))


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def json(self, system, prompt, schema, max_tokens=4000):
        self.calls.append((system, prompt))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('[nota]\ntimezone = "America/Bogota"\nui_language = "es"\n')
    return Agent(tmp_path)


def send(agent, tmp_path, llm, *texts, meta=None, now=NOW):
    box = ListOutbox()
    for i, t in enumerate(texts):
        FileInbox.drop(tmp_path / "in", id=f"{now:%H%M}-{i}", sender="me", text=t, meta=meta or {})
    nota_inbox.run(agent, FileInbox(tmp_path / "in"), llm, box, "me", now)
    return box.messages


def test_saves_as_is_without_the_model(agent, tmp_path):
    llm = FakeLLM([])
    assert send(agent, tmp_path, llm, "Decidí dejar el VPS en Hetzner", "/nota /compras no es comando aquí") == ["📝", "📝"]
    assert [e["text"] for e in ns.entries(agent.state)] == ["Decidí dejar el VPS en Hetzner", "/compras no es comando aquí"]
    assert llm.calls == [] and (agent.state / "journal" / "2026-12.jsonl").exists()


def test_voice_note_from_relay_is_marked(agent, tmp_path):
    assert send(agent, tmp_path, FakeLLM([]), "idea: un bot para el mercado", meta={"voice": True}) == ["📝🎙️"]
    assert ns.entries(agent.state)[0]["source"] == "voice"


def test_same_message_is_never_saved_twice(agent, tmp_path):
    ns.append(agent.state, "hola", NOW, entry_id="m1")
    ns.append(agent.state, "hola", NOW, entry_id="m1")
    assert len(ns.entries(agent.state)) == 1


def test_ask_uses_matching_notes_with_dates(agent, tmp_path):
    ns.append(agent.state, "Pensando en mover el VPS a otro proveedor", datetime(2026, 12, 1, 9, 0))
    ns.append(agent.state, "Compré café", datetime(2026, 12, 2, 9, 0))
    ns.append(agent.state, "Decidí: el vps se queda en Hetzner, más barato", datetime(2026, 12, 5, 21, 0))
    llm = FakeLLM([{"answer": "Que se queda en Hetzner (5 dic).", "found": True}])
    assert send(agent, tmp_path, llm, "/buscar ¿qué decidí sobre el VPS?") == ["Que se queda en Hetzner (5 dic)."]
    _, prompt = llm.calls[0]
    assert "[2026-12-05 21:00] Decidí: el vps se queda en Hetzner" in prompt and "café" not in prompt


def test_relay_intent_ask_and_errors(agent, tmp_path):
    ns.append(agent.state, "Reunión con Juan sobre el contrato", datetime(2026, 12, 10, 15, 0))
    llm = FakeLLM([{"answer": "Hablaron del contrato (10 dic).", "found": True}, LLMError("down")])
    assert send(agent, tmp_path, llm, "¿qué hablé con Juan?", meta={"intent": "ask"}) == ["Hablaron del contrato (10 dic)."]
    assert "inténtalo" in send(agent, tmp_path, llm, "/buscar Juan")[0]
    assert len(ns.entries(agent.state)) == 1   # questions are not saved as notes


def test_search_matches_without_accents_and_falls_back_to_recent(agent):
    ns.append(agent.state, "Revisión médica: todo bien", datetime(2026, 12, 3, 8, 0))
    ns.append(agent.state, "Otra cosa", datetime(2026, 12, 4, 8, 0))
    assert [e["text"] for e in ns.search(agent.state, "medica", NOW)] == ["Revisión médica: todo bien"]
    assert len(ns.search(agent.state, "zzz nada", NOW)) == 2   # no match: recent context


def test_week_summary(agent, tmp_path):
    assert nota_week.build(agent, FakeLLM([]), NOW).startswith("🗒️ Esta semana no anotaste")
    ns.append(agent.state, "Viejo", datetime(2026, 12, 1, 8, 0))
    ns.append(agent.state, "Terminé el PR de Remi", datetime(2026, 12, 12, 18, 0))
    llm = FakeLLM([{"summary": "Lo que pasó: terminaste el PR de Remi."}])
    text = nota_week.build(agent, llm, NOW)
    assert text.startswith("🗒️ Tu semana (1 notas)") and "PR de Remi" in text
    assert "Viejo" not in llm.calls[0][1]
    assert send(agent, tmp_path, FakeLLM([{"summary": "ok"}]), "/semana")[0].startswith("🗒️ Tu semana")


def test_switch_and_dry_run(agent, tmp_path):
    (agent.state / "inbox-off").touch()
    assert send(agent, tmp_path, FakeLLM([]), "hola") == []
    (agent.state / "inbox-off").unlink()
    (agent.state / "dry-run").touch()
    later = NOW.replace(minute=1)
    assert send(agent, tmp_path, FakeLLM([]), "x", now=later) == ["📝", "📝"]   # "hola" is still there (not acked)
    assert ns.entries(agent.state) == []
