#!/usr/bin/env python3
"""Lector inbox (timer, every minute; or woken by Relay): links in, short summaries out.

    message with links ──► fetch each (public http(s) only, 3 MB, 20 s) ──► one model call: title, summary, tags, worth
                       ──► state/shelf.json ──► "📚 title (N min) + summary (id)"
    /pila  unread, best first · /leido <id> mark read · /help

A link already on the shelf is not fetched again. A page that can't be read (paywall, JS-only, PDF...) is still kept,
with the link only. Switches (state/): inbox-off, stop-all, dry-run.
"""
import re
import sys
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import lector_fetch  # noqa: E402

from agentkit import LLM, Agent, JsonStore, LLMError, channels, guarded, single_run, strict, telegram_alert  # noqa: E402

URL_RE = re.compile(r"https?://[^\s<>\"']+")
MAX_LINKS = 3
SCHEMA = strict({"title": {"type": "string"}, "summary": {"type": "string"},
                 "tags": {"type": "array", "items": {"type": "string"}}, "worth": {"type": "integer"}})
TEXTS = {
    "es": {"help": "Mándame enlaces y te guardo un resumen. El sábado te mando los 3 mejores sin leer.\n"
                   "/pila sin leer · /leido <id> ya lo leí",
           "unreadable": "(no pude leer la página: {why}; guardé el enlace)", "dup": "📚 Ya lo tenías: {title} (id {id})",
           "empty": "📚 No tienes nada pendiente por leer.", "pile": "📚 Por leer:", "read": "✔️ Leído: {title}",
           "no_id": "No encuentro el {id}. Mira /pila."},
    "en": {"help": "Send me links and I'll keep a summary. On Saturday you get the 3 best unread ones.\n"
                   "/pile unread · /read <id> mark as read",
           "unreadable": "(couldn't read the page: {why}; link saved)", "dup": "📚 Already saved: {title} (id {id})",
           "empty": "📚 Nothing left to read.", "pile": "📚 To read:", "read": "✔️ Read: {title}",
           "no_id": "Can't find {id}. See /pile."},
}


def texts(agent):
    return TEXTS.get(agent.get("lector.ui_language", "es"), TEXTS["es"])


def default():
    return {"next_id": 1, "items": [], "handled": {}}


def unread(data):
    return sorted((i for i in data["items"] if i["state"] == "unread"), key=lambda i: (-i["worth"], i["added"]))


def card(i, t):
    mins = f" ({i['minutes']} min)" if i.get("minutes") else ""
    return f"📚 {i['title']}{mins}\n{i['summary']}\n{i['url']} (id {i['id']})"


def summarize(agent, llm, fetch, url):
    """The shelf item for one link (not saved yet)."""
    t = texts(agent)
    item = {"url": url, "title": url, "summary": "", "tags": [], "worth": 2, "minutes": 0}
    try:
        final, title, text = fetch(url)
    except lector_fetch.FetchError as e:
        item["summary"] = t["unreadable"].format(why=str(e)[:80])
        return item
    item.update(url=final, title=title or final, minutes=lector_fetch.minutes_to_read(text))
    if len(text) < 300:
        item["summary"] = t["unreadable"].format(why="casi sin texto")
        return item
    system = (AGENT_DIR / "prompts" / "summarize.md").read_text().format(
        about_me=agent.get("lector.about_me", "(not given)"), language=agent.get("lector.language", "Spanish"))
    try:
        s = llm.json(system, f"URL: {final}\nTitle: {title}\n\n{text[:60_000]}", SCHEMA, max_tokens=1500)
    except LLMError as e:
        item["summary"] = t["unreadable"].format(why=f"el modelo no respondió: {str(e)[:60]}")
        return item
    item.update(title=s["title"].strip() or item["title"], summary=s["summary"].strip(),
                tags=[x.strip().lower() for x in s["tags"]][:3], worth=min(5, max(1, int(s["worth"]))))
    return item


def command(text, data, t):
    cmd, _, arg = text.strip().partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/pila", "/pile"):
        items = unread(data)
        if not items:
            return t["empty"]
        return "\n".join([t["pile"]] + [f"{i['id']}. {'⭐' * i['worth']} {i['title']} ({i['minutes']} min)"
                                        for i in items[:20]])
    if cmd in ("/leido", "/leído", "/read"):
        i = next((x for x in data["items"] if x["id"] == arg.strip()), None)
        if not i:
            return t["no_id"].format(id=arg.strip() or "?")
        i["state"] = "read"
        return t["read"].format(title=i["title"])
    return t["help"]


def run(agent, inbox, llm, outbox, chat, fetch=lector_fetch.fetch, now=None) -> dict:
    report = {"messages": 0, "saved": 0, "dups": 0}
    sw = agent.switches
    if sw.is_off("inbox"):
        return report
    t = texts(agent)
    store = JsonStore(agent.state / "shelf.json", default())
    for msg in inbox.fetch():
        report["messages"] += 1
        replies = store.load().get("handled", {}).get(str(msg.id))
        if replies is None and msg.text.strip().startswith("/"):
            with store.edit(save=not sw.dry_run) as data:
                replies = [command(msg.text, data, t)]
                data.setdefault("handled", {})[str(msg.id)] = replies
        elif replies is None:
            urls = list(dict.fromkeys(URL_RE.findall(msg.text)))[:MAX_LINKS]
            replies = [] if urls else [t["help"]]
            for url in urls:
                url = url.rstrip(".,;:!?)")
                known = next((i for i in store.load()["items"] if i["url"] == url), None)
                if known:
                    replies.append(t["dup"].format(title=known["title"], id=known["id"]))
                    report["dups"] += 1
                    continue
                item = summarize(agent, llm, fetch, url)   # slow part: outside the lock
                with store.edit(save=not sw.dry_run) as data:
                    item.update(id=str(data["next_id"]), state="unread", added=now or time.time(), digested_at=None)
                    data["next_id"] += 1
                    data["items"].append(item)
                replies.append(card(item, t))
                report["saved"] += 1
            with store.edit(save=not sw.dry_run) as data:
                data.setdefault("handled", {})[str(msg.id)] = replies
                for k in list(data["handled"])[:-200]:
                    del data["handled"][k]
        for r in replies:
            outbox.send(chat, r)
        if not sw.dry_run:
            inbox.ack(msg)
    return report


def main():
    agent = Agent(AGENT_DIR)
    with single_run(agent.state / "lector_inbox.lock") as mine, guarded(agent, "lector-inbox", telegram_alert(agent)):
        if not mine:
            return
        inbox, outbox, chat = channels(agent)
        llm = LLM(agent.get("llm.model", "claude-opus-5-5"), agent.get("llm.effort", "low"))
        print(run(agent, inbox, llm, outbox, chat))


if __name__ == "__main__":
    main()
