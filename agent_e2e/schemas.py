"""Declarative tool schemas: agents/<name>/*.json instead of hardcoded Python.

Every JSON file in the agent's folder (except agent.json) maps tool names
to their description + JSON-Schema parameters. Files are merged, so one
agent can split schemas per domain (tools.json, billing.json).

The model only ever sees schemas for tools the agent's registry exposes;
a tool registered in the environment but missing a schema is simply not
sent to the model.
"""
from __future__ import annotations

import json
from pathlib import Path

_CACHE: dict[str, dict] = {}


def load_tool_schemas(agent_dir: Path | None) -> dict[str, dict]:
    """Load and merge every agents/<name>/*.json except agent.json.
    Missing dir -> no schemas (a chat-only agent needs none)."""
    if agent_dir is None:
        return {}
    key = str(agent_dir)
    if key in _CACHE:
        return _CACHE[key]
    schemas: dict[str, dict] = {}
    if agent_dir.is_dir():
        for path in sorted(agent_dir.glob("*.json")):
            if path.name == "agent.json":
                continue
            schemas.update(json.loads(path.read_text()))
    _CACHE[key] = schemas
    return schemas
