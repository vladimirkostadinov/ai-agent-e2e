"""Generic OpenAI-compatible chat-completions transport.

Driven entirely by a provider manifest: endpoint, model, temperature and
auth headers all come from providers/<name>/provider.json (scenario
`live` blocks override the manifest defaults). No provider names, URLs,
key names or prompts appear in this file.

Any API speaking the OpenAI chat-completions wire format (Mistral, Azure
OpenAI, OpenRouter, vLLM, Ollama, ...) works with this single class and
a provider.json - zero code per provider.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

from .environment import ToolEnvironment
from .live_base import LiveToolLoop
from .plugins import auth_headers


class OpenAIChatLLM(LiveToolLoop):
    """Live LLM for any OpenAI-compatible endpoint, configured by manifest."""

    def __init__(self, env: ToolEnvironment, manifest: dict, cfg: dict,
                 schemas: dict[str, dict] | None = None):
        super().__init__(env, schemas=schemas or {},
                         system_prompt=cfg.get("system_prompt"),
                         temperature=cfg.get("temperature", 0.0),
                         max_steps=cfg.get("max_steps", 10),
                         remember=cfg.get("remember", False))
        self.manifest = manifest
        self.label = manifest.get("name", "live")
        self.endpoint = cfg.get("endpoint")
        if not self.endpoint:
            raise ValueError(
                f"provider '{self.label}' has no endpoint: set "
                f"providers/{self.label}/provider.json defaults.endpoint "
                f"or the scenario's live.endpoint")
        self.model = cfg.get("model")
        self.auth_scheme = cfg.get("auth")  # None -> manifest default scheme
        # Rate-limit resilience: HTTP 429 (and 5xx) are transient. Without
        # retries a rate-limited call surfaces as a fake test failure
        # ("(mistral) API error: HTTP Error 429" failing contains checks).
        # Knobs are config, not code: provider.json defaults or a scenario
        # live/judge block ("retries": N, "retry_backoff_s": seconds).
        self.retries = max(0, int(cfg.get("retries", 3)))
        self.retry_backoff_s = float(cfg.get("retry_backoff_s", 2.0))

    def _chat(self, messages: list[dict], tools: list[dict]) -> dict:
        return self.call(messages, tools=tools)

    def call(self, messages: list[dict], tools: list[dict] | None = None,
             response_format: dict | None = None) -> dict:
        """One HTTP round trip. Also used directly by the LLM judge."""
        body: dict = {"messages": messages,
                      "temperature": self.temperature}
        if self.model:
            body["model"] = self.model
        if tools:
            body["tools"] = tools
        if response_format:
            body["response_format"] = response_format
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json"}
        headers.update(auth_headers(self.manifest, self.auth_scheme))
        req = urllib.request.Request(self.endpoint, data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                retryable = e.code == 429 or 500 <= e.code < 600
                if not retryable or attempt >= self.retries:
                    if e.code == 429:
                        raise RuntimeError(
                            f"rate-limited by the API (HTTP 429) after "
                            f"{attempt + 1} attempt(s); slow down runs or "
                            f"increase 'retries' (currently {self.retries}) "
                            f"in the provider manifest or scenario live block"
                        ) from e
                    raise
                wait = self.retry_backoff_s * (2 ** attempt)
                retry_after = e.headers.get("Retry-After") if e.headers else None
                if retry_after:
                    try:
                        wait = max(wait, float(retry_after))
                    except ValueError:
                        pass  # non-numeric Retry-After (HTTP date): ignore
                print(f"  ({self.label}) HTTP {e.code}; retrying in "
                      f"{wait:.0f}s (attempt {attempt + 1}/{self.retries})",
                      file=sys.stderr)
                time.sleep(wait)
                attempt += 1
