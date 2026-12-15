import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import mail_digest  # noqa: E402
import mail_pass  # noqa: E402
from imap_mailbox import Mail, parse, reply_draft  # noqa: E402

from agentkit import Agent, FileOutbox, LLMError, Refused, Unavailable  # noqa: E402

NOW = 1_800_000_000


def mail(uid, sender="ana@example.com", subject="Hola", body="¿Nos vemos mañana?"):
    return Mail(uid=uid, message_id=f"<{uid}@x>", sender=sender, sender_name=sender.split("@")[0], to="me@x.com",
                subject=subject, date="", body=body)


class FakeMailbox:
    def __init__(self, mails, max_uid=10):
        self.mails, self._max, self.drafts = mails, max_uid, []

    def max_uid(self):
        return self._max

    def fetch_new(self, last_uid, limit):
        return [m for m in self.mails if m.uid > last_uid][:limit]

    def append_draft(self, d):
        self.drafts.append(d)


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.prompts = answers, []

    def json(self, system, prompt, schema, max_tokens=4000):
        self.prompts.append(prompt)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"reason": "", "reply_draft": "", **a}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[rules]\nlanguage="Spanish"\nvip=["boss@work.com"]\nignore=["shop.com"]\n[mail]\nfrom="me@x.com"\n')
    return Agent(tmp_path)


def started(agent, last_uid=10):
    mail_pass.JsonStore(agent.state / "triage.json").save({"last_uid": last_uid, "items": []})


def test_first_run_starts_from_newest_without_history(agent, tmp_path):
    mb, llm = FakeMailbox([mail(5)], max_uid=42), FakeLLM([])
    out = mail_pass.run(agent, mb, llm, FileOutbox(tmp_path / "out"), "me", now=NOW)
    assert out["seen"] == 0 and llm.prompts == []
    assert mail_pass.JsonStore(agent.state / "triage.json").load()["last_uid"] == 42


def test_urgent_alerts_and_reply_becomes_draft(agent, tmp_path):
    started(agent)
    mb = FakeMailbox([mail(11, subject="Servidor caído"), mail(12), mail(13, sender="deals@shop.com")])
    llm = FakeLLM([{"category": "urgent", "summary": "Se cayó el servidor"},
                   {"category": "needs_reply", "summary": "Ana pregunta por mañana", "reply_draft": "¡Sí, nos vemos!"}])
    out_box = FileOutbox(tmp_path / "out")
    out = mail_pass.run(agent, mb, llm, out_box, "me", now=NOW)
    assert out == {"seen": 3, "triaged": 2, "alerts": 1, "drafts": 1, "ignored": 1, "errors": 0, "unsorted": 0,
                   "bills": 0}
    assert "Servidor caído" in out_box.sent()[0]["text"]
    [d] = mb.drafts
    assert d["To"] == "ana@example.com" and d["Subject"] == "Re: Hola" and d["In-Reply-To"] == "<12@x>"
    assert mail_pass.JsonStore(agent.state / "triage.json").load()["last_uid"] == 13
    assert len(llm.prompts) == 2  # the ignored sender never reached the model


def test_switches_and_dry_run(agent, tmp_path):
    started(agent)
    (agent.state / "mail-off").touch()
    assert mail_pass.run(agent, FakeMailbox([mail(11)]), FakeLLM([]), FileOutbox(tmp_path / "o"), "me")["seen"] == 0
    (agent.state / "mail-off").unlink()
    (agent.state / "alerts-off").touch()
    (agent.state / "drafts-off").touch()
    mb, box = FakeMailbox([mail(11)]), FileOutbox(tmp_path / "o")
    mail_pass.run(agent, mb, FakeLLM([{"category": "urgent", "summary": "x", "reply_draft": "y"}]), box, "me", NOW)
    assert box.sent() == [] and mb.drafts == []
    for f in ("alerts-off", "drafts-off"):
        (agent.state / f).unlink()
    (agent.state / "dry-run").touch()
    mb = FakeMailbox([mail(12)])
    mail_pass.run(agent, mb, FakeLLM([{"category": "needs_reply", "summary": "x", "reply_draft": "y"}]), box, "me", NOW)
    assert mb.drafts == []
    assert mail_pass.JsonStore(agent.state / "triage.json").load()["last_uid"] == 11  # dry run didn't record 12


def triage(agent):
    return mail_pass.JsonStore(agent.state / "triage.json").load()


def test_refused_email_is_unsorted_not_fyi_and_does_not_block(agent, tmp_path):
    started(agent)
    mb = FakeMailbox([mail(11), mail(12)])
    out = mail_pass.run(agent, mb, FakeLLM([Refused("cyber"), {"category": "fyi", "summary": "ok"}]),
                        FileOutbox(tmp_path / "o"), "me", NOW)
    assert out["errors"] == 1 and out["unsorted"] == 1 and out["triaged"] == 2
    first = triage(agent)["items"][0]
    assert first["category"] == "unsorted" and "check it yourself" in first["summary"]


def test_api_down_stops_the_pass_and_retries_the_same_email(agent, tmp_path):
    # Before: an API outage filed every email as "fyi" and moved on, so an urgent one was never alerted.
    started(agent)
    box = FileOutbox(tmp_path / "o")
    mb = FakeMailbox([mail(11, subject="Servidor caído"), mail(12)])
    out = mail_pass.run(agent, mb, FakeLLM([Unavailable("overloaded")]), box, "me", NOW)
    assert out["triaged"] == 0 and triage(agent)["last_uid"] == 10 and triage(agent)["items"] == []
    out = mail_pass.run(agent, mb, FakeLLM([{"category": "urgent", "summary": "caído"}, {"category": "fyi",
                                                                                         "summary": "ok"}]),
                        box, "me", NOW)
    assert out["alerts"] == 1 and triage(agent)["last_uid"] == 12 and triage(agent).get("tries") == {}


def test_bad_answer_is_retried_then_kept_as_unsorted(agent, tmp_path):
    started(agent)
    mb, box = FakeMailbox([mail(11)]), FileOutbox(tmp_path / "o")
    for _ in range(mail_pass.MAX_TRIES - 1):
        assert mail_pass.run(agent, mb, FakeLLM([LLMError("cut off")]), box, "me", NOW)["triaged"] == 0
    out = mail_pass.run(agent, mb, FakeLLM([LLMError("cut off")]), box, "me", NOW)
    assert out["unsorted"] == 1 and triage(agent)["last_uid"] == 11


def test_unsorted_from_vip_alerts(agent, tmp_path):
    started(agent)
    box = FileOutbox(tmp_path / "o")
    out = mail_pass.run(agent, FakeMailbox([mail(11, sender="boss@work.com")]), FakeLLM([Refused("x")]), box, "me",
                        NOW)
    assert out["alerts"] == 1 and box.sent()[0]["text"].startswith("⚠️")


def test_alert_cap_per_hour(agent, tmp_path):
    started(agent)
    agent.config["alerts"] = {"max_per_hour": 2}
    box = FileOutbox(tmp_path / "o")
    mail_pass.run(agent, FakeMailbox([mail(i) for i in range(11, 15)]),
                  FakeLLM([{"category": "urgent", "summary": str(i)} for i in range(4)]), box, "me", NOW)
    assert len(box.sent()) == 2


def test_digest(agent, tmp_path):
    items = [{"at": NOW - 100, "from": "Ana", "subject": "Hola", "category": "needs_reply", "summary": "pregunta",
              "draft": True},
             {"at": NOW - 100, "from": "Shop", "subject": "Oferta", "category": "newsletter", "summary": ""},
             {"at": NOW - 90000, "from": "Old", "subject": "old", "category": "urgent", "summary": "old"}]
    mail_pass.JsonStore(agent.state / "triage.json").save({"last_uid": 1, "items": items})
    box = FileOutbox(tmp_path / "o")
    text = mail_digest.run(agent, box, "me", now=NOW)
    assert "2 new" in text and "draft ready" in text and "1 newsletters" in text and "old" not in text
    items.append({"at": NOW - 50, "from": "Bank", "subject": "Alerta", "category": "unsorted", "summary": "revisar"})
    mail_pass.JsonStore(agent.state / "triage.json").save({"last_uid": 1, "items": items})
    assert "Couldn't sort these" in mail_digest.run(agent, box, "me", now=NOW)
    assert mail_digest.build([], NOW).startswith("📭")


def test_parse_html_and_draft_subject():
    m = EmailMessage()
    m["From"] = "Ana <ANA@Example.com>"
    m["Subject"] = "Re: plan"
    m["Message-ID"] = "<1@x>"
    m.set_content("<p>Hola&nbsp;<b>Cris</b></p><script>x()</script>", subtype="html")
    parsed = parse(7, bytes(m))
    assert parsed.sender == "ana@example.com" and "Hola" in parsed.body and "x()" not in parsed.body
    assert reply_draft(parsed, "me@x.com", "ok")["Subject"] == "Re: plan"


# ---- bills -> Remi, deliveries -----------------------------------------------------------------------------------
import json  # noqa: E402
import shutil  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

REMI_SRC = AGENT_DIR.parent / "reminder-agent"
DEC_1_10AM_BOGOTA = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def side_by_side(tmp_path, monkeypatch):
    """mail-agent and reminder-agent next to each other, as in this repo."""
    iris, remi = tmp_path / "mail-agent", tmp_path / "reminder-agent"
    iris.mkdir()
    (remi / "pipeline").mkdir(parents=True)
    shutil.copy(REMI_SRC / "pipeline" / "remi_store.py", remi / "pipeline")
    (remi / "config.toml").write_text('[remi]\ntimezone = "America/Bogota"\n')
    (iris / "config.toml").write_text('[rules]\nlanguage="Spanish"\n[mail]\nfrom="me@x.com"\n')
    monkeypatch.setenv("AGENT_HOME", str(iris))
    a = Agent(iris)
    started(a)
    return a, remi


def remi_items(remi):
    p = remi / "state" / "reminders.json"
    return json.loads(p.read_text())["items"] if p.exists() else []


def bill(due, payee="EPM", amount="$182.000"):
    return {"category": "receipt", "summary": "Factura", "bill_payee": payee, "bill_amount": amount, "bill_due": due}


def test_bill_becomes_a_remi_reminder_the_day_before_once(side_by_side, tmp_path):
    agent, remi = side_by_side
    mb = FakeMailbox([mail(11, sender="facturas@epm.com"), mail(12, sender="facturas@epm.com")])
    out = mail_pass.run(agent, mb, FakeLLM([bill("2026-12-15"), bill("2026-12-15", payee="epm")]),
                        FileOutbox(tmp_path / "o"), "me", DEC_1_10AM_BOGOTA)
    assert out["bills"] == 2
    [r] = remi_items(remi)   # the reminder email for the same bill adds nothing
    assert r["due"] == "2026-12-14T09:00" and r["state"] == "pending" and r["repeat"] == "none"
    assert r["text"] == "💸 Pagar EPM $182.000 (vence 15/12)"
    text = mail_digest.build(triage(agent)["items"], DEC_1_10AM_BOGOTA)
    assert "💸 Bills (2)" in text and "EPM $182.000 — due 2026-12-15 · ⏰ Remi: 2026-12-14 09:00" in text


def test_bill_due_today_goes_off_today_and_past_ones_only_reach_the_digest(side_by_side, tmp_path):
    agent, remi = side_by_side
    mb = FakeMailbox([mail(11), mail(12)])
    mail_pass.run(agent, mb, FakeLLM([bill("2026-12-01", payee="Claro"), bill("2026-11-28", payee="Gas")]),
                  FileOutbox(tmp_path / "o"), "me", DEC_1_10AM_BOGOTA - 3 * 3600)   # 07:00 Bogotá
    assert [(r["text"].split(" (")[0], r["due"]) for r in remi_items(remi)] == [("💸 Pagar Claro $182.000",
                                                                                 "2026-12-01T09:00")]
    assert [i["bill"]["remi"] for i in triage(agent)["items"]] == ["2026-12-01T09:00", None]


def test_bills_switch_and_dry_run_leave_remi_alone(side_by_side, tmp_path):
    agent, remi = side_by_side
    (agent.state / "bills-off").touch()
    mail_pass.run(agent, FakeMailbox([mail(11)]), FakeLLM([bill("2026-12-15")]), FileOutbox(tmp_path / "o"), "me",
                  DEC_1_10AM_BOGOTA)
    (agent.state / "bills-off").unlink()
    (agent.state / "dry-run").touch()
    mail_pass.run(agent, FakeMailbox([mail(12)]), FakeLLM([bill("2026-12-16")]), FileOutbox(tmp_path / "o"), "me",
                  DEC_1_10AM_BOGOTA)
    assert remi_items(remi) == []


def test_delivery_line_in_the_digest(side_by_side, tmp_path):
    agent, _ = side_by_side
    llm = FakeLLM([{"category": "receipt", "summary": "Envío", "delivery": "Amazon: audífonos llegan el jueves 4"}])
    mail_pass.run(agent, FakeMailbox([mail(11)]), llm, FileOutbox(tmp_path / "o"), "me", DEC_1_10AM_BOGOTA)
    text = mail_digest.build(triage(agent)["items"], DEC_1_10AM_BOGOTA)
    assert "📦 On the way (1)\n• Amazon: audífonos llegan el jueves 4" in text
