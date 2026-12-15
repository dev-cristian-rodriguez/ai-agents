"""Small JSON state files with atomic writes and an exclusive lock (a restart never leaves half a file)."""
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path


class JsonStore:
    def __init__(self, path, default=None):
        self.path = Path(path)
        self.default = {} if default is None else default

    def load(self):
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return json.loads(json.dumps(self.default))

    def save(self, data) -> None:
        """Atomic. The temp name carries the pid, so two processes saving at once never trip over one shared .tmp."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)

    @contextmanager
    def edit(self, save: bool = True):
        """with store.edit() as data: ... -> saved on exit, one writer at a time. Every process that changes the same
        file must go through edit(): a plain load() ... save() can overwrite what another process saved in between.
        save=False (dry runs) takes the lock and reads, but writes nothing. Inside the block, store.save(data) saves
        early (after each item), still under the lock."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(self.path.suffix + ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.load()
            yield data
            if save:
                self.save(data)


@contextmanager
def single_run(lock_path):
    """Skip this run if another one of the same pass is still going (timers can overlap)."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
