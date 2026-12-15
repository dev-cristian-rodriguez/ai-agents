"""Voice note -> text. Pluggable, chosen in config.toml [voice] engine:

    "faster-whisper"  local (default): pip install --user faster-whisper. Free, and the audio never leaves the
                      server. "small" runs fine on a CPU for short notes; "medium" is more accurate and slower.
    "command"         any program that prints the transcript, e.g. whisper.cpp:
                      command = "/opt/whisper.cpp/main -m /opt/models/ggml-small.bin -l es -nt -f {file}"
                      (run without a shell; {file} is replaced by the audio path)
    "none"            voice notes are answered with "write it, please".
"""
import shlex
import subprocess


class TranscribeError(Exception):
    pass


class FasterWhisper:
    def __init__(self, model="small", language="es"):
        self.model_name, self.language, self._model = model, language or None, None

    def __call__(self, path) -> str:
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise TranscribeError("faster-whisper is not installed (pip install --user faster-whisper)") from e
        if self._model is None:   # loaded once per process: Relay is a long-running service
            self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        segments, _ = self._model.transcribe(str(path), language=self.language, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()


class Command:
    def __init__(self, command: str, timeout_s: int = 300):
        if "{file}" not in command:
            raise ValueError("[voice] command must contain {file}")
        self.argv, self.timeout_s = shlex.split(command), timeout_s

    def __call__(self, path) -> str:
        argv = [a.replace("{file}", str(path)) for a in self.argv]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout_s)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise TranscribeError(str(e)[:200]) from e
        if r.returncode != 0:
            raise TranscribeError((r.stderr or r.stdout).strip()[-200:])
        return r.stdout.strip()


def from_config(agent):
    engine = agent.get("voice.engine", "faster-whisper")
    if engine == "none":
        return None
    if engine == "command":
        return Command(agent.get("voice.command", ""), agent.get("voice.timeout_s", 300))
    return FasterWhisper(agent.get("voice.model", "small"), agent.get("voice.language", "es"))
