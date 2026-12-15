#!/usr/bin/env python3
"""Relay: one Telegram bot for every personal agent, and voice for all of them.

    Telegram (long polling) ──► voice? ──► transcribe ──► "🎙️ «transcript»"
                             ──► route:
                                   /list /done /snooze /compras /compra /ya …  ──► Remi
                                   /buscar /semana /nota                       ──► Nota
                                   /pila /leido, or any link                   ──► Lector
                                   anything else: one small model call         ──► remi | ask (Nota) | note (Nota)
                             ──► drop the message in <agent>/state/inbox/new/ ──► wake that agent now
                             ──► ack on Telegram

Relay is the only process that reads the bot. The agents read their file inbox ([inbox] source = "relay") and
answer the owner themselves, through the same bot. If routing fails, the message is kept as a note: a thought is
never lost. Relay never answers in an agent's name, except for its own /help and voice notices.

    python3 pipeline/relay.py           run forever (systemd service)
    python3 pipeline/relay.py --once    one pass, no long polling (tests, debugging)

Switches (state/): relay-off (pause; messages wait on Telegram), stop-all, dry-run (prints where each message would
go, drops nothing, acks nothing).
"""
import argparse
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import transcribe  # noqa: E402

from agentkit import (LLM, Agent, DryRunOutbox, FileInbox, JsonStore, LLMError, guarded,  # noqa: E402
                      strict, telegram_alert)

AGENTS = {   # route -> (folder setting, default folder, script that reads its inbox)
    "remi": ("routes.remi", "../reminder-agent", "pipeline/remi_inbox.py"),
    "nota": ("routes.nota", "../journal-agent", "pipeline/nota_inbox.py"),
    "lector": ("routes.lector", "../readlater-agent", "pipeline/lector_inbox.py"),
}
COMMANDS = {
    "remi": {"/list", "/done", "/cancel", "/snooze", "/compras", "/lista", "/compra", "/ya", "/vaciar", "/shopping",
             "/buy", "/got", "/clear"},
    "nota": {"/buscar", "/semana", "/nota", "/search", "/week", "/note"},
    "lector": {"/pila", "/leido", "/leído", "/pile", "/read"},
}
URL_RE = re.compile(r"https?://\S+")
SCHEMA = strict({"route": {"type": "string", "enum": ["remi", "ask", "note"]}})
TEXTS = {
    "es": {"help": "Escríbeme o mándame una nota de voz:\n"
                   "• «recuérdame…», «agrega leche a la lista» → Remi\n"
                   "• un enlace → Lector lo resume\n"
                   "• «¿qué decidí sobre…?» → Nota busca en tus notas\n"
                   "• cualquier otra cosa → Nota la guarda\n"
                   "Comandos: /list /snooze /compras (Remi) · /buscar /semana (Nota) · /pila /leido (Lector)",
           "heard": "🎙️ «{text}»", "no_voice": "🎙️ Aún no entiendo notas de voz aquí; escríbemelo, por favor.",
           "voice_failed": "🎙️ No pude transcribir la nota ({why}); ¿me la escribes?",
           "too_long": "🎙️ La nota dura más de {max} min; mándala más corta o escríbela.",
           "empty_voice": "🎙️ No escuché nada en la nota.", "fallback": "(lo guardé como nota)",
           "unknown_cmd": "No conozco {cmd}. /help"},
    "en": {"help": "Write to me or send a voice note:\n"
                   "• \"remind me…\", \"add milk to the list\" → Remi\n"
                   "• a link → Lector summarizes it\n"
                   "• \"what did I decide about…?\" → Nota searches your notes\n"
                   "• anything else → Nota keeps it\n"
                   "Commands: /list /snooze /shopping (Remi) · /search /week (Nota) · /pile /read (Lector)",
           "heard": "🎙️ \"{text}\"", "no_voice": "🎙️ I can't read voice notes here yet; please write it.",
           "voice_failed": "🎙️ I couldn't transcribe it ({why}); can you write it?",
           "too_long": "🎙️ The note is longer than {max} min; send a shorter one or write it.",
           "empty_voice": "🎙️ I heard nothing in that note.", "fallback": "(kept as a note)",
           "unknown_cmd": "I don't know {cmd}. /help"},
}


def texts(agent):
    return TEXTS.get(agent.get("relay.ui_language", "es"), TEXTS["es"])


def targets(agent) -> dict:
    """Route -> agent folder, only for agents that exist next to Relay."""
    out = {}
    for name, (key, default, script) in AGENTS.items():
        folder = (agent.home / agent.get(key, default)).resolve()
        if (folder / script).exists():
            out[name] = folder
    return out


def route(agent, llm, text: str, available: dict) -> tuple[str | None, dict, bool]:
    """(agent name, meta for it, fell back to a note?). None: Relay answers itself (/help, unknown command)."""
    stripped = text.strip()
    if stripped.startswith("/"):
        cmd = stripped.split()[0].split("@")[0].lower()
        if cmd in ("/help", "/start"):
            return None, {}, False
        owner = next((a for a, cmds in COMMANDS.items() if cmd in cmds and a in available), None)
        return owner, {}, False
    if URL_RE.search(stripped) and "lector" in available:
        return "lector", {}, False
    try:
        r = llm.json((AGENT_DIR / "prompts" / "route.md").read_text(), stripped, SCHEMA, max_tokens=200)["route"]
    except LLMError:
        r = None
    if r == "remi" and "remi" in available:
        return "remi", {}, False
    if r == "ask" and "nota" in available:
        return "nota", {"intent": "ask"}, False
    if "nota" in available:
        return "nota", {"intent": "save"}, r != "note"
    return None, {}, False   # no agent can keep free text: Relay answers with /help


def wake(folder: Path, script: str) -> None:
    """Runs the agent's inbox pass now, in the background (its own single-run lock prevents doubles; if it is busy, the
    agent's minute timer picks the message up)."""
    subprocess.Popen([sys.executable, str(folder / script)], cwd=folder, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def hear(agent, tg, transcriber, msg, t) -> tuple[str | None, str]:
    """(transcript or None, what to tell the owner)."""
    att = next((a for a in msg.attachments if a.get("type") == "voice"), None)
    if att is None:
        return msg.text, ""
    if transcriber is None:
        return None, t["no_voice"]
    max_min = agent.get("voice.max_minutes", 5)
    if att.get("duration", 0) > max_min * 60:
        return None, t["too_long"].format(max=max_min)
    with tempfile.TemporaryDirectory(prefix="relay-voice-") as d:
        try:
            path = tg.download(att["file_id"], Path(d) / "note.ogg")
            text = transcriber(path).strip()
        except Exception as e:  # noqa: BLE001 - download or engine failure: tell the owner, never lose the message
            return None, t["voice_failed"].format(why=str(e)[:80])
    if not text:
        return None, t["empty_voice"]
    caption = f"{msg.text.strip()}\n" if msg.text.strip() else ""
    return caption + text, t["heard"].format(text=text[:500])


def run_once(agent, tg, llm, outbox, chat, transcriber=None, waker=wake, poll_s: int = 0) -> dict:
    report = {"messages": 0, "routed": {}, "voice": 0, "fallback": 0}
    sw = agent.switches
    if sw.is_off("relay"):
        return report
    t, available = texts(agent), targets(agent)
    handled = JsonStore(agent.state / "relay.json", {"handled": []})
    for msg in tg.fetch(poll_s=poll_s):
        report["messages"] += 1
        if msg.id in handled.load()["handled"]:   # dropped before a crash, not acked: don't drop it twice
            if not sw.dry_run:
                tg.ack(msg)
            continue
        text, notice = hear(agent, tg, transcriber, msg, t)
        voice = bool(msg.attachments)
        report["voice"] += voice
        if notice:
            outbox.send(chat, notice)
        if text is None:   # nothing to route (voice failed): the owner was told
            if not sw.dry_run:
                tg.ack(msg)
            continue
        name, meta, fell_back = route(agent, llm, text, available)
        if name is None:
            cmd = text.strip().split()[0] if text.strip() else ""
            known = cmd.split("@")[0].lower() in ("/help", "/start")
            outbox.send(chat, t["unknown_cmd"].format(cmd=cmd) if cmd.startswith("/") and not known else t["help"])
        elif sw.dry_run:
            print(f"[dry-run] {name} {meta} ← {text[:120]}")
        else:
            FileInbox.drop(available[name] / "state" / "inbox", id=f"tg{msg.id}", channel="telegram",
                           sender=msg.sender, chat=msg.chat, text=text, ts=msg.ts, name=msg.name,
                           meta={**meta, "voice": voice})
            with handled.edit() as d:
                d["handled"] = (d["handled"] + [msg.id])[-500:]
            waker(available[name], AGENTS[name][2])
        if name:
            report["routed"][name] = report["routed"].get(name, 0) + 1
        if fell_back:
            report["fallback"] += 1
            outbox.send(chat, t["fallback"])
        if not sw.dry_run:
            tg.ack(msg)
    return report


def main():
    p = argparse.ArgumentParser(description="Relay: one bot, voice, routing")
    p.add_argument("--once", action="store_true")
    args = p.parse_args()
    agent = Agent(AGENT_DIR)
    from agentkit.telegram import Telegram
    chat = agent.secret("TELEGRAM_CHAT_ID")
    tg = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), chat, JsonStore(agent.state / "telegram.json"))
    outbox = DryRunOutbox() if agent.switches.dry_run else tg
    llm = LLM(agent.get("llm.model", "claude-opus-5-5"), agent.get("llm.effort", "low"))
    transcriber = transcribe.from_config(agent)
    while True:
        try:
            with guarded(agent, "relay", telegram_alert(agent)):
                report = run_once(agent, tg, llm, outbox, chat, transcriber, poll_s=0 if args.once else 50)
            if report["messages"]:
                print(report, flush=True)
        except Exception:  # noqa: BLE001 - guarded() already alerted (throttled); keep the service alive
            if args.once:
                raise
            time.sleep(10)
        if args.once:
            return
        if agent.switches.is_off("relay"):
            time.sleep(30)


if __name__ == "__main__":
    main()
