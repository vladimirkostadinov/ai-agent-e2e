"""Shared live tool-calling loop.

All live providers run the same agent loop:
send messages + tool schemas, execute tool calls on the ToolEnvironment,
feed results back, until the model produces a final reply. The only thing
that differs between providers is the HTTP transport (`_chat`).

That shared loop lives here so provider adapters stay thin: live.py and
wire.py and any custom adapter only implement `_chat()` plus auth headers.

Tool schemas are declarative: loaded from tools/*.json (see schemas.py).
The system prompt comes from the agent registry (agents/*.json) - no
prompts are hardcoded in provider code.
"""
from __future__ import annotations

import json
from typing import Any

from .environment import ToolEnvironment


class LiveToolLoop:
    """Provider-agnostic live agent loop.

    Subclasses implement `_chat(messages, tools) -> response_dict`.
    `respond()` has the same interface the driver expects from every LLM:
    {"tools": [...], "executed": True, "reply": str}.
    """

    label = "live"

    def __init__(self, env: ToolEnvironment,
                 schemas: dict[str, dict] | None = None,
                 system_prompt: str | None = None,
                 temperature: float = 0.0,
                 max_steps: int = 10,
                 remember: bool = False):
        self.env = env
        self.schemas = schemas or {}
        self.system_prompt = system_prompt  # None -> no system message
        self.temperature = temperature
        self.max_steps = max_steps
        self.remember = remember
        self.history: list[dict] = []  # used when remember=True

    # --- transport, implemented per provider -------------------------------
    def _chat(self, messages: list[dict], tools: list[dict]) -> dict:
        raise NotImplementedError

    @staticmethod
    def _content_to_text(content) -> str:
        """Flatten message content: a string stays, a list of typed blocks
        (e.g. thinking/text, as returned by mistral-large and other
        reasoning models) is joined into the text parts only."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(block.get("text", ""))
                    elif "text" in block and block.get("type") != "thinking":
                        parts.append(block["text"])
                elif isinstance(block, str):
                    parts.append(block)
            return "\n".join(p for p in parts if p)
        return str(content)

    def _error_reply(self, trajectory: list[dict], text: str) -> dict:
        # "error" marks the decision as a transport/API failure: the runner
        # FAILs the scenario with this text instead of running assertions
        # against an error string.
        return {"tools": trajectory, "executed": True, "reply": text,
                "error": text}

    @staticmethod
    def _usage_of(data: dict) -> dict:
        """Normalize a provider usage block to {prompt, completion, total}."""
        u = data.get("usage") or {}
        return {
            "prompt": int(u.get("prompt_tokens", 0)),
            "completion": int(u.get("completion_tokens", 0)),
            "total": int(u.get("total_tokens", 0)),
        }

    @staticmethod
    def _add_usage(a: dict, b: dict) -> dict:
        return {k: a.get(k, 0) + b.get(k, 0) for k in ("prompt", "completion", "total")}

    # --- shared loop --------------------------------------------------------
    def _build_tools(self) -> list[dict]:
        """OpenAI/Mistral-style tool payload: only the tools the agent's
        registry exposes, each with its declarative schema."""
        return [
            {"type": "function", "function": {"name": name, **self.schemas[name]}}
            for name in self.env._registry
            if name in self.schemas
        ]

    def respond(self, user_text: str, state: dict) -> dict:
        tools = self._build_tools()
        messages: list[dict] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        if self.remember:
            messages.extend(self.history)
        messages.append({"role": "user", "content": user_text})
        trajectory: list[dict] = []
        usage = {"prompt": 0, "completion": 0, "total": 0}

        for _ in range(self.max_steps):
            try:
                data = self._chat(messages, tools)
            except Exception as e:  # HTTPError, URLError, timeouts
                return self._error_reply(
                    trajectory, f"({self.label}) API error: {e}")
            usage = self._add_usage(usage, self._usage_of(data))
            msg = data["choices"][0]["message"]
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                reply = self._content_to_text(msg.get("content"))
                if self.remember:
                    self.history.append({"role": "user", "content": user_text})
                    self.history.append({"role": "assistant", "content": reply})
                return {"tools": trajectory, "executed": True, "reply": reply,
                        "usage": usage}
            messages.append(msg)  # assistant message with tool_calls
            for tc in tool_calls:
                fn = tc["function"]
                args = json.loads(fn["arguments"] or "{}")
                call = self.env.call(fn["name"], args)
                payload: Any = (call.result if call.error is None
                                else {"error": call.error})
                entry = {"name": fn["name"], "args": args,
                         "result": json.loads(json.dumps(payload))}
                nested = self.env.drain_nested()
                if nested:  # e.g. a delegation tool's subagent chain
                    entry["nested"] = json.loads(json.dumps(nested))
                trajectory.append(entry)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": json.dumps(payload),
                })

        return self._error_reply(
            trajectory, f"({self.label}) max_steps exceeded without a final reply")
