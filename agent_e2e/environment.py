"""Tool environment: seeded state, tool registry, config-declared error
injection. Completely generic - no tool is hardcoded here.

Tool implementations come from environment plugins:
`environments/<name>/tools.py` defines `register(env)`, and the plugin's
`environment.json` manifest declares the toolset. `env.seed` in the
scenario config seeds state; `on_tool_error` injects failures (chaos
testing) - all pure config.

In a real project a plugin's tools.py wraps your real tool functions
(LangChain @tool, LangGraph nodes, plain functions); the framework,
scenarios, assertions and providers stay unchanged."""
from __future__ import annotations

import json
from typing import Callable

from .models import ToolCall


class ToolEnvironment:
    def __init__(self, seed: dict | None = None, errors: dict | None = None):
        self.state: dict = json.loads(json.dumps(seed or {}))
        self.errors: dict = errors or {}
        self._registry: dict[str, Callable] = {}
        # Side channel for call detail that must NOT ride back to the
        # model in the tool result (which would cost tokens and change
        # the agent's inputs). A delegation tool records the subagent's
        # full chain here; the live loop drains it into the trajectory
        # entry for that call, so cassettes capture the nested chain
        # without the orchestrator's conversation ever seeing it.
        self._nested: list[dict] = []

    def register(self, name: str, fn: Callable):
        self._registry[name] = fn

    def record_nested(self, entry: dict) -> None:
        """Attach structured call detail to the NEXT trajectory entry."""
        self._nested.append(entry)

    def drain_nested(self) -> list[dict]:
        out, self._nested = self._nested, []
        return out

    def call(self, name: str, args: dict) -> ToolCall:
        if name in self.errors:
            kind = self.errors[name]
            if kind in ("timeout", "error"):
                return ToolCall(name, args, error=f"{kind} (injected)")
        fn = self._registry.get(name)
        if fn is None:
            return ToolCall(name, args, error=f"unknown tool {name}")
        try:
            return ToolCall(name, args, result=fn(**args))
        except Exception as e:  # noqa: BLE001
            return ToolCall(name, args, error=str(e))
