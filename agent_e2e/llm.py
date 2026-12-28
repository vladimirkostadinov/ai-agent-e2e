"""LLM layer.

StubLLM: scripted model driven entirely by the scenario's `stub_script`
config - each user message maps to the tool calls the agent should make.
Deterministic, free, no API keys. Real project: LangChain FakeChatModel.

LiveLLM: pluggable live-mode model. Implement `respond` with your real LLM
call (Mistral / OpenAI / local). Everything else in the framework is
unchanged. Live scenarios can declare `rubric` expectations judged by
this model."""
from __future__ import annotations


class StubLLM:
    def __init__(self, script: dict[str, dict]):
        self.script = script

    def respond(self, user_text: str, state: dict) -> dict:
        entry = self.script.get(user_text)
        if entry is None:
            return {"tools": [], "reply": f"(stub) no script for: {user_text}"}
        return entry


class LiveLLM:
    def __init__(self, model: str, judge_threshold: float = 4.0):
        self.model = model
        self.judge_threshold = judge_threshold

    def respond(self, user_text: str, state: dict) -> dict:
        raise NotImplementedError(
            "Live mode: plug in your LLM API call here "
            "(see agent_e2e/llm.py docstring)."
        )
