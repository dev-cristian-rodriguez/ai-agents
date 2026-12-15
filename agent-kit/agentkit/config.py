"""Where an agent lives and how it is configured.

Each agent folder has:
    config.toml   settings (committed; no secrets)
    .env          secrets, KEY=value, chmod 600 (never committed)
    state/        switches and JSON state (never committed)

AGENT_HOME overrides the folder (useful to run the same code against a test copy).
"""
import os
import tomllib
from pathlib import Path

from .switches import Switches


def load_env(path) -> dict:
    env = {}
    p = Path(path)
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class Agent:
    def __init__(self, folder, home_from_env: bool = True):
        """home_from_env=False: another agent's folder (AGENT_HOME names this process's own agent only)."""
        self.home = Path((os.environ.get("AGENT_HOME") if home_from_env else None) or folder).resolve()
        cfg = self.home / "config.toml"
        self.config = tomllib.loads(cfg.read_text()) if cfg.exists() else {}
        self.env = {**load_env(self.home / ".env"), **{k: v for k, v in os.environ.items() if k.isupper()}}
        self.state = self.home / "state"
        self.switches = Switches(self.state)

    def get(self, dotted: str, default=None):
        node = self.config
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def secret(self, name: str) -> str:
        value = self.env.get(name, "")
        if not value:
            raise KeyError(f"{name} is missing (put it in {self.home / '.env'})")
        return value
