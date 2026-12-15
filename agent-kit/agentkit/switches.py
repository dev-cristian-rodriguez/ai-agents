"""Kill switches, as in Jerry: a file in the state folder turns a feature off.

    state/stop-all        everything stops
    state/<name>-off      only that feature stops
    state/dry-run         everything runs but nothing is sent or written outside the state folder

The file's content is just a note for humans (who turned it off and why).
"""
from pathlib import Path


class Switches:
    def __init__(self, state_dir):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def is_off(self, name: str) -> bool:
        return (self.dir / "stop-all").exists() or (self.dir / f"{name}-off").exists()

    def turn_off(self, name: str, reason: str = "") -> None:
        (self.dir / f"{name}-off").write_text(reason)

    def turn_on(self, name: str) -> None:
        (self.dir / f"{name}-off").unlink(missing_ok=True)

    @property
    def dry_run(self) -> bool:
        return (self.dir / "dry-run").exists()
