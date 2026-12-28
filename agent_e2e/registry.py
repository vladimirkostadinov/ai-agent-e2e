"""Agent registry: one self-contained folder per agent.

    agents/<name>/agent.json        - identity: system prompt + toolset
    agents/<name>/tools.json        - tool JSON-Schemas the model sees
    agents/<name>/environment/      - optional tool implementations
        environment.json            - manifest (declared toolset)
        tools.py                    - register(env) functions

Everything specific to ONE agent lives in ONE folder: its prompt, its tool
schemas, its environment code, and its knowledge files. agent.json lists
knowledge globs; the loader injects those files into the system prompt
declaratively - no code, no vector DB, no retrieval service required:

    "knowledge": ["knowledge/*.md"]
    "skills":    ["skills/*.md"]

A scenario references
the agent by name (`"agent": "support"`); the environment then exposes ONLY
the tools the agent declares. A stub script that calls a tool outside the
agent's toolset fails with 'unknown tool', which is exactly what you want:
the config now catches agent-capability drift too (e.g. a support agent
that suddenly can delete accounts).

An agent with no environment/ folder is a pure chat agent: it gets an
empty tool environment, which is itself worth testing.
"""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path

from .environment import ToolEnvironment
from .plugins import register_env_tools


def agent_dir(agents_dir: Path, agent_name: str) -> Path:
    return Path(agents_dir) / agent_name


def load_agent_config(agents_dir: Path, agent_name: str) -> dict:
    """Load agents/<name>/agent.json. Unknown agent -> clear error."""
    path = agent_dir(agents_dir, agent_name) / "agent.json"
    if not path.is_file():
        available = sorted(
            p.parent.name for p in Path(agents_dir).glob("*/agent.json"))
        raise ValueError(
            f"unknown agent '{agent_name}'; available: {available or 'none'}")
    return json.loads(path.read_text())


def load_agent_knowledge(agents_dir: Path, agent_cfg: dict,
                         key: str = "knowledge") -> str:
    """Load the agent's knowledge/skill files (globs relative to its
    folder) and render them as one text block. Missing glob -> empty
    string (an agent without knowledge is fine); a listed file that
    matches nothing of the literal path -> clear error, so typos fail
    loudly."""
    patterns = agent_cfg.get(key) or []
    if isinstance(patterns, str):
        patterns = [patterns]
    adir = Path(agents_dir)
    parts: list[str] = []
    for pattern in patterns:
        matches = sorted(glob.glob(str(adir / pattern)))
        if not matches and os.sep not in pattern and "*" not in pattern:
            raise FileNotFoundError(
                f"knowledge file '{pattern}' not found in agent folder")
        for path in matches:
            rel = os.path.relpath(path, adir)
            parts.append(f"## {rel}\n\n{Path(path).read_text().strip()}")
    if not parts:
        return ""
    return "\n\n---\n\n".join(parts)


def apply_agent_tools(env: ToolEnvironment, agent_cfg: dict) -> None:
    """Restrict the environment's tool registry to the agent's declared
    toolset. `tools: null` keeps every registered tool (demo behavior)."""
    declared = agent_cfg.get("tools")
    if declared is None:
        return
    allowed = set(declared)
    for name in list(env._registry):
        if name not in allowed:
            del env._registry[name]


def build_environment(agents_dir: Path, scenario: dict) -> ToolEnvironment:
    """Create the environment for a scenario from the AGENT's folder:
    agents/<agent>/environment/* tools + agent toolset restriction +
    scenario seed + chaos config."""
    env = ToolEnvironment(
        seed=scenario.get("env", {}).get("seed"),
        errors=scenario.get("on_tool_error", {}),
    )
    agent_name = scenario.get("agent")
    if agent_name:
        env_dir = agent_dir(agents_dir, agent_name) / "environment"
        manifest_path = env_dir / "environment.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            manifest["name"] = manifest.get("name") or agent_name
            manifest["_dir"] = str(env_dir)
            register_env_tools(env, manifest)
        # no environment/ folder -> pure chat agent, empty environment
        apply_agent_tools(env, load_agent_config(agents_dir, agent_name))
    return env
