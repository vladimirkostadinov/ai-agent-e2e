"""Core data structures shared across the framework."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    name: str
    args: dict
    result: Any = None
    error: str | None = None


@dataclass
class TurnResult:
    output: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    state_snapshot: dict = field(default_factory=dict)
    steps: int = 0
    tokens: dict = field(default_factory=dict)
    # trajectory: the raw decision's tool entries (name, args, and when
    # present the recorded result and nested sub-chain). Not asserted
    # against; it is failure CONTEXT, so a FAILing scenario can say
    # which subagent was consulted and what it replied.
    trajectory: list[dict] = field(default_factory=list)
    # tokens: {"prompt": int, "completion": int, "total": int} reported by
    # the provider for this turn's model calls (zero in stub mode; recorded
    # values in replay mode, live values in live/drift mode).
    # error: set when the agent transport itself failed (HTTP timeout,
    # provider API error, max_steps exceeded). The scenario then FAILs
    # with this text as the reason - assertions never run against an
    # error reply.
    error: str | None = None
