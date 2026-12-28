"""Agent driver: runs one user turn against the environment + LLM and records
the full trajectory for the assertion engine.

Real project: replace this with a wrapper around your LangGraph graph
(astream + checkpoints, one TurnResult per super-step)."""
from __future__ import annotations

import json

from .environment import ToolEnvironment
from .llm import LiveLLM, StubLLM
from .models import TurnResult


class AgentDriver:
    def __init__(self, env: ToolEnvironment, llm: StubLLM | LiveLLM,
                 max_steps: int = 10, replay_tools: str = "re-execute"):
        self.env = env
        self.llm = llm
        self.max_steps = max_steps
        # "re-execute" (default): recorded tools run again against fresh
        # state, so replays reflect current tool behavior. "recorded": a
        # scenario opts into cassette-restored tool results; tools whose
        # recorded entry carries a "result" are NOT executed. For
        # delegation tools (whose execution is a nested LLM call) this
        # makes replay free and fully offline; restored tools also skip
        # side effects on env.state, so prefer re-execution for tools
        # that mutate state.
        self.replay_tools = replay_tools

    def send(self, message: str) -> TurnResult:
        result = TurnResult(output="")
        decision = self.llm.respond(message, self.env.state)
        if decision.get("executed"):
            # Live mode: the LLM already ran the tool loop against the env
            # (e.g. MistralLiveLLM); record the trajectory without re-running.
            from .models import ToolCall
            for call in decision.get("tools", []):
                result.tool_calls.append(
                    ToolCall(call["name"], call.get("args", {}))
                )
                result.steps += 1
        else:
            for call in decision.get("tools", []):
                if result.steps >= self.max_steps:
                    break
                if (self.replay_tools == "recorded"
                        and "result" in call):
                    from .models import ToolCall
                    result.tool_calls.append(ToolCall(
                        call["name"], call.get("args", {}),
                        result=call["result"]))
                else:
                    result.tool_calls.append(
                        self.env.call(call["name"], call.get("args", {}))
                    )
                result.steps += 1
        result.output = decision.get("reply", "")
        # Keep the raw tool entries (with results and nested chains)
        # for failure context: a FAIL should say which subagent ran.
        result.trajectory = decision.get("tools", []) or []
        result.tokens = decision.get("usage") or {}
        result.error = decision.get("error")
        result.state_snapshot = json.loads(json.dumps(self.env.state))
        return result
