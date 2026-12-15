"""Health: a timer that crashes only shows up as a failed systemd unit, and nobody reads those. Wrap each pass:

    with guarded(agent, "mail-pass", telegram_alert(agent)):
        ...the pass...

- A crash: the owner gets one Telegram message (at most every ALERT_EVERY_H hours per job, so a pass that crashes
  every minute doesn't flood the chat), then the error is raised again so systemd still marks the run failed.
- The first good run after a crash says it recovered.
- Optional dead man's switch: put HEALTHCHECK_URL_<JOB> in .env (e.g. HEALTHCHECK_URL_MAIL_PASS=https://hc-ping.com/…).
  Each good run pings it, a crash pings <url>/fail. It also catches what no alert can: the server being down.

Neither the alert nor the ping can break the pass: their own errors are swallowed.
"""
import time
import urllib.request
from contextlib import contextmanager

from .store import JsonStore

ALERT_EVERY_H = 6


def ping(url: str, suffix: str = "") -> None:
    if not url.startswith("https://"):
        return
    try:
        urllib.request.urlopen(url.rstrip("/") + suffix, timeout=10).close()
    except Exception:  # noqa: BLE001 - the pass must never fail because of the ping
        pass


def telegram_alert(agent):
    """An alert function that writes to the owner's chat (prints in dry run). Built lazily: if the Telegram secrets
    are missing, the alert fails quietly and the original error still reaches systemd."""
    def send(text: str) -> None:
        if agent.switches.dry_run:
            print(f"[dry-run] alert: {text}")
            return
        from .telegram import Telegram
        Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), agent.secret("TELEGRAM_CHAT_ID")).send(None, text)
    return send


@contextmanager
def guarded(agent, job: str, alert=None, now=None):
    url = agent.env.get("HEALTHCHECK_URL_" + job.upper().replace("-", "_"), "")
    store = JsonStore(agent.state / "health.json")
    try:
        yield
    except Exception as e:
        ping(url, "/fail")
        t = now or time.time()
        last = store.load().get(job, {})
        if alert and ("alerted_at" not in last or t - last["alerted_at"] >= ALERT_EVERY_H * 3600):
            try:
                alert(f"⚠️ {job} failed: {type(e).__name__}: {str(e)[:300]}\n"
                      f"(I'll tell you again in {ALERT_EVERY_H} h if it keeps failing)")
                with store.edit() as d:
                    d[job] = {"alerted_at": t, "failing": True}
            except Exception:  # noqa: BLE001 - e.g. Telegram itself is what's broken
                pass
        raise
    ping(url)
    if store.load().get(job, {}).get("failing"):
        try:
            if alert:
                alert(f"✅ {job} works again.")
            with store.edit() as d:
                d.pop(job, None)
        except Exception:  # noqa: BLE001
            pass
