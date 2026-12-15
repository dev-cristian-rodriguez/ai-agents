"""Jobs: Jerry's "encargos". A job is a piece of work that needs tools (search the web, read pages, write a file).
It runs Claude Code headless in its own folder:

    jobs/<id>/TASK.md        what to do (written by the agent)
    jobs/<id>/PROGRESS.md    notes Claude keeps while working (lets a retry continue where it stopped)
    jobs/<id>/DELIVERY.json  {"text": "...", "files": ["relative/path", ...]}  written by Claude when done
    jobs/<id>/status.json    attempts, result, cost
    jobs/<id>/run.log

Claude never sends anything itself: the agent reads DELIVERY.json and delivers it. Tools are limited by
`allowed_tools` (no shell by default).
"""
import json
import subprocess
import time
import uuid
from pathlib import Path

RULES = """You are running unattended as a background job. Rules:
- Work only inside the current folder. Never touch files outside it.
- Keep short notes of what you did in PROGRESS.md, so another attempt can continue if this one stops.
- You cannot message anyone. When done, write DELIVERY.json: {"text": "<the result for the person, ready to read>",
  "files": ["<files you created in this folder, if any>"]}.
- If the task is impossible or unclear, still write DELIVERY.json explaining why, in one or two sentences.
"""

DEFAULT_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch")
MAX_FILE_BYTES = 15_000_000


class Jobs:
    def __init__(self, root, model="claude-opus-5-5", allowed_tools=DEFAULT_TOOLS, attempts=3, timeout_s=3600,
                 claude_bin="claude", runner=subprocess.run):
        self.root = Path(root)
        self.model, self.allowed_tools, self.attempts = model, tuple(allowed_tools), attempts
        self.timeout_s, self.claude_bin, self.runner = timeout_s, claude_bin, runner

    def create(self, title: str, task: str, meta: dict | None = None) -> Path:
        jid = time.strftime("%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        d = self.root / jid
        d.mkdir(parents=True)
        (d / "TASK.md").write_text(f"# {title}\n\n{task}\n")
        self._status(d, {"id": jid, "title": title, "state": "new", "created": time.time(), "attempts": [],
                         "meta": meta or {}})
        return d

    def run(self, d: Path) -> dict | None:
        """Runs the job until DELIVERY.json exists or attempts run out. Returns the validated delivery or None."""
        st = self._status(d)
        st["state"] = "running"
        self._status(d, st)
        for n in range(self.attempts):
            prompt = RULES + ("\nA previous attempt stopped; read PROGRESS.md first.\n" if n else "") + \
                "\n=== TASK ===\n" + (d / "TASK.md").read_text()
            cmd = [self.claude_bin, "-p", "--model", self.model, "--output-format", "json",
                   "--permission-mode", "acceptEdits", "--allowedTools", ",".join(self.allowed_tools)]
            t0 = time.time()
            try:
                r = self.runner(cmd, input=prompt, cwd=d, capture_output=True, text=True, timeout=self.timeout_s)
                out = (r.stdout or "").strip()
                try:
                    info = json.loads(out.splitlines()[-1]) if out else {}
                except json.JSONDecodeError:
                    info = {}
                ok = r.returncode == 0 and not info.get("is_error")
                note = (info.get("result") or r.stderr or out or "")[-300:]
            except subprocess.TimeoutExpired:
                ok, note, info = False, "timeout", {}
            st["attempts"].append({"ok": ok, "seconds": round(time.time() - t0), "usd": info.get("total_cost_usd"),
                                   "note": note})
            self._status(d, st)
            with open(d / "run.log", "a") as log:
                log.write(f"attempt {n + 1}: {'ok' if ok else 'failed'} {note}\n")
            delivery = self.delivery(d)
            if delivery:
                st["state"] = "done"
                self._status(d, st)
                return delivery
        st["state"] = "failed"
        self._status(d, st)
        return None

    def delivery(self, d: Path) -> dict | None:
        """DELIVERY.json, keeping only files that are regular files inside the job folder (no symlinks, no
        escaping the folder, size-capped): Claude wrote it, so it is checked before anything leaves the machine."""
        try:
            data = json.loads((d / "DELIVERY.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            return None
        files, base = [], d.resolve()
        for f in data.get("files") or []:
            p = d / str(f)
            if p.is_symlink() or not p.is_file():
                continue
            rp = p.resolve()
            if base not in rp.parents or rp.stat().st_size > MAX_FILE_BYTES:
                continue
            files.append(rp)
        return {"text": data["text"].strip(), "files": files}

    def _status(self, d: Path, st: dict | None = None) -> dict:
        p = d / "status.json"
        if st is None:
            return json.loads(p.read_text())
        p.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        return st
