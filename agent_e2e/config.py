"""Config layer: loads the optional global config.json.

A config.json can override any subset of DEFAULT_CONFIG's sections.
No config.json? Everything still runs on defaults."""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "defaults": {
        "max_steps": 10,
        "timeout_s": 120,
    },
    "modes": {
        "stub": {"llm": "stub", "tags": ["*"]},
        "replay": {"llm": "cassette", "tags": ["*"]},
        "live": {"llm": "real", "tags": ["live"], "pass_rate_min": 0.85},
    },
    # Suites: one entry per live agent / provider. Each suite pins its own
    # scenario directory and mode, so different agents are tested in
    # isolation:  python3 run.py --suite mistral
    "suites": {},
}


def load_config(base_dir: Path) -> dict:
    """Merge user config.json over DEFAULT_CONFIG (per section, shallow)."""
    config_path = base_dir / "config.json"
    if config_path.is_file():
        user_cfg = json.loads(config_path.read_text())
        for section, value in user_cfg.items():
            if isinstance(value, dict) and isinstance(DEFAULT_CONFIG.get(section), dict):
                DEFAULT_CONFIG[section].update(value)
            else:
                DEFAULT_CONFIG[section] = value
    return DEFAULT_CONFIG
