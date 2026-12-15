import itertools
import socket
import sys
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import lector_fetch  # noqa: E402
import lector_inbox as li  # noqa: E402
import lector_weekend  # noqa: E402

from agentkit import Agent, FileInbox, JsonStore, LLMError  # noqa: E402

NOW = 1_800_000_000
ARTICLE = "palabra " * 690   # ~3 minutes


class ListOutbox:
    def __init__(self):
        self.messages = []

    def send(self, chat, text, reply_to=None, files=()):
        self.messages.append(text)


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def json(self, system, prompt, schema, max_tokens=4000):
        self.calls.append(prompt)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"title": "", "summary": "", "tags": [], "worth": 3, **a}


def fake_fetch(pages):
    def fetch(url):
        page = pages[url]
        if isinstance(page, Exception):
            raise page
        return page
    return fetch


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('[lector]\nui_language = "es"\n')
    return Agent(tmp_path)


IDS = itertools.count()


def send(agent, tmp_path, llm, fetch, *texts):
    box = ListOutbox()
    for t in texts:
        FileInbox.drop(tmp_path / "in", id=f"m{next(IDS)}", sender="me", text=t)
    li.run(agent, FileInbox(tmp_path / "in"), llm, box, "me", fetch=fetch, now=NOW)
    return box.messages


def shelf(agent):
    return JsonStore(agent.state / "shelf.json", li.default()).load()


def test_link_is_fetched_summarized_and_kept(agent, tmp_path):
    fetch = fake_fetch({"https://blog.example/agents": ("https://blog.example/agents", "Blog", ARTICLE)})
    llm = FakeLLM([{"title": "Agentes personales", "summary": "Tres ideas.", "tags": ["IA"], "worth": 9}])
    [reply] = send(agent, tmp_path, llm, fetch, "mira esto https://blog.example/agents.")
    assert reply == "📚 Agentes personales (3 min)\nTres ideas.\nhttps://blog.example/agents (id 1)"
    [item] = shelf(agent)["items"]
    assert item["worth"] == 5 and item["tags"] == ["ia"] and item["state"] == "unread"   # worth clamped to 1-5
    assert "URL: https://blog.example/agents" in llm.calls[0]


def test_same_link_twice_is_not_fetched_again(agent, tmp_path):
    fetch = fake_fetch({"https://a.example/x": ("https://a.example/x", "X", ARTICLE)})
    send(agent, tmp_path, FakeLLM([{"title": "X"}]), fetch, "https://a.example/x")
    llm = FakeLLM([])
    assert send(agent, tmp_path, llm, fetch, "otra vez https://a.example/x") == ["📚 Ya lo tenías: X (id 1)"]
    assert llm.calls == [] and len(shelf(agent)["items"]) == 1


def test_unreadable_pages_keep_the_link(agent, tmp_path):
    fetch = fake_fetch({"https://pay.example/a": lector_fetch.FetchError("HTTPError: 403"),
                        "https://js.example/b": ("https://js.example/b", "App", "Enable JavaScript"),
                        "https://c.example/c": ("https://c.example/c", "C", ARTICLE)})
    replies = send(agent, tmp_path, FakeLLM([LLMError("down")]), fetch,
                   "https://pay.example/a https://js.example/b https://c.example/c")
    assert len(replies) == 3 and all("guardé el enlace" in r for r in replies)
    assert [i["url"] for i in shelf(agent)["items"]] == ["https://pay.example/a", "https://js.example/b",
                                                         "https://c.example/c"]


def test_pile_and_read_commands(agent, tmp_path):
    fetch = fake_fetch({"https://a.example/1": ("https://a.example/1", "", ARTICLE),
                        "https://a.example/2": ("https://a.example/2", "", ARTICLE)})
    send(agent, tmp_path, FakeLLM([{"title": "Uno", "worth": 2}, {"title": "Dos", "worth": 5}]), fetch,
         "https://a.example/1 https://a.example/2")
    assert send(agent, tmp_path, FakeLLM([]), fetch, "/pila") == ["📚 Por leer:\n2. ⭐⭐⭐⭐⭐ Dos (3 min)\n1. ⭐⭐ Uno (3 min)"]
    assert send(agent, tmp_path, FakeLLM([]), fetch, "/leido 2") == ["✔️ Leído: Dos"]
    assert send(agent, tmp_path, FakeLLM([]), fetch, "/leido 9")[0].startswith("No encuentro")
    assert [i["state"] for i in shelf(agent)["items"]] == ["unread", "read"]
    assert send(agent, tmp_path, FakeLLM([]), fetch, "hola")[0].startswith("Mándame enlaces")


def test_weekend_pick_best_unread_once_every_two_weeks(agent, tmp_path):
    data = li.default()
    for n, worth in enumerate([1, 4, 5, 3, 2], 1):
        data["items"].append({"id": str(n), "url": f"https://x/{n}", "title": f"T{n}", "summary": "s", "tags": [],
                              "worth": worth, "minutes": 4, "state": "unread", "added": NOW - n, "digested_at": None})
    data["items"][2]["state"] = "read"   # T3 (worth 5) was already read
    JsonStore(agent.state / "shelf.json").save(data)
    box = ListOutbox()
    text = lector_weekend.run(agent, box, "me", now=NOW)
    assert [line for line in text.splitlines() if line.startswith("📚")] == ["📚 T2 (4 min)", "📚 T4 (4 min)",
                                                                             "📚 T5 (4 min)"]
    assert lector_weekend.run(agent, box, "me", now=NOW + 7 * 86400).count("📚") == 1   # only T1 is left
    assert lector_weekend.run(agent, box, "me", now=NOW + 8 * 86400) is None


def test_only_public_addresses_are_fetched(monkeypatch):
    answers = {"intranet.local": "192.168.1.10", "metadata.example": "169.254.169.254", "me.example": "127.0.0.1",
               "public.example": "93.184.215.14"}
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, port: [(None, None, None, "", (answers[host], 0))])
    for url in ("http://intranet.local/", "http://metadata.example/latest", "https://me.example:8080/admin",
                "ftp://public.example/f", "javascript:alert(1)"):
        with pytest.raises(lector_fetch.FetchError):
            lector_fetch.check_url(url)
    assert lector_fetch.check_url("https://public.example/post") == "https://public.example/post"


def test_html_to_text():
    page = ('<html><head><title>Old</title><meta property="og:title" content="Real &amp; title"></head>'
            "<body><nav>menu</nav><script>x=1</script><h1>Hi</h1><p>One</p><p>Two</p><footer>f</footer></body></html>")
    title, text = lector_fetch.html_to_text(page)
    assert title == "Real & title" and "menu" not in text and "x=1" not in text and "One" in text and "f" not in text
    assert lector_fetch.minutes_to_read("w " * 460) == 2
