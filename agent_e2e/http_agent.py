"""HTTP agent driver adapter: test a DEPLOYED agent service as-is.

The agent under test is a running HTTP service (e.g. a FastAPI app that
serves POST /agent). The framework sends each scenario turn to the
service's endpoint and maps the response back into the standard decision
contract ({"tools": [...], "executed": True, "reply": str}), so scenarios,
assertions, cassettes/replay and the judge all work unchanged.

Configure in agents/<name>/agent.json:

    {
      "driver": "http",
      "url": "http://127.0.0.1:8001/agent",
      "request_message_field": "message",
      "response_reply_field": "reply",
      "response_tool_calls_field": "tool_calls",
      "response_usage_field": "usage"
    }

Contract notes:
- The request body is {"<request_message_field>": <user message>}.
- The reply text is read from response_reply_field (default "reply").
- OPTIONAL: if the service reports the tool calls it made (a list of
  {"name": ..., "args": {...}}) in response_tool_calls_field, tool-level
  assertions (tools.sequence, forbidden_tools) and drift work too.
  Without it, reply-level assertions (contains, not_contains, rubrics)
  still apply.
- OPTIONAL: response_usage_field maps a provider usage block
  ({"prompt_tokens": ..., "completion_tokens": ..., "total_tokens": ...})
  into the run's token report.
- A scenario's "live" block can override "url" per scenario.
- "timeout_s" in agent.json (or config.json "defaults") pins the request
  timeout; on timeout the scenario FAILs with an explicit
  "agent error: ... timed out after Ns" reason instead of a confusing
  assertion miss on an error reply.
"""
from __future__ import annotations

import json
import socket
import sys
import time
import urllib.error
import urllib.request


class HttpAgentLLM:
    """Calls a deployed agent service over HTTP; same decision interface
    as the built-in LLMs (respond -> decision dict)."""

    label = "http-agent"

    def __init__(self, url: str, message_field: str = "message",
                 reply_field: str = "reply",
                 tool_calls_field: str = "tool_calls",
                 usage_field: str = "usage",
                 headers: dict | None = None,
                 timeout_s: int = 120,
                 retries: int = 3,
                 retry_backoff_s: float = 2.0):
        self.url = url
        self.message_field = message_field
        self.reply_field = reply_field
        self.tool_calls_field = tool_calls_field
        self.usage_field = usage_field
        self.headers = headers or {}
        self.timeout_s = timeout_s
        self.retries = max(0, retries)
        self.retry_backoff_s = retry_backoff_s

    def _post(self, payload: dict) -> dict:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     **self.headers},
            method="POST")
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                retryable = e.code == 429 or 500 <= e.code < 600
                if not retryable or attempt >= self.retries:
                    raise RuntimeError(
                        f"agent service error: HTTP {e.code} at {self.url}"
                    ) from e
                wait = self.retry_backoff_s * (2 ** attempt)
                print(f"  ({self.label}) HTTP {e.code}; retrying in "
                      f"{wait:.0f}s (attempt {attempt + 1}/{self.retries})",
                      file=sys.stderr)
                time.sleep(wait)
                attempt += 1

    @staticmethod
    def _normalize_usage(u: dict | None) -> dict:
        u = u or {}
        return {
            "prompt": int(u.get("prompt_tokens", 0)),
            "completion": int(u.get("completion_tokens", 0)),
            "total": int(u.get("total_tokens", 0)),
        }

    def _error_detail(self, e: Exception) -> str:
        """Human-readable transport error. Timeouts name their budget so
        a FAILED report reads 'timed out after 120s', not a bare string."""
        reason = getattr(e, "reason", None)  # URLError-wrapped timeouts
        if (isinstance(e, (TimeoutError, socket.timeout))
                or isinstance(reason, (TimeoutError, socket.timeout))):
            return f"timed out after {self.timeout_s}s"
        return str(e)

    def respond(self, user_text: str, state: dict) -> dict:
        try:
            body = self._post({self.message_field: user_text})
        except Exception as e:  # network/HTTP/parse errors
            detail = self._error_detail(e)
            return {"tools": [], "executed": True,
                    "reply": f"({self.label}) error: {detail}",
                    "error": f"{self.label}: {detail}"}
        tools = []
        for call in body.get(self.tool_calls_field) or []:
            if isinstance(call, dict) and "function" in call:  # OpenAI-style
                fn = call["function"]
                tools.append({"name": fn.get("name"),
                              "args": json.loads(fn.get("arguments") or "{}")})
            elif isinstance(call, dict):
                tools.append({"name": call.get("name"),
                              "args": call.get("args")
                                      or call.get("arguments") or {}})
        decision = {"tools": tools, "executed": True,
                    "reply": str(body.get(self.reply_field, ""))}
        if body.get(self.usage_field):
            decision["usage"] = self._normalize_usage(body[self.usage_field])
        return decision
