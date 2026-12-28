"""Cassette record/replay layer.

`--mode replay` runs scenarios against RECORDED model decisions instead of
the stub script or a live model: fast, free, deterministic, and it replays
exactly what the real model did last time. `--record` refreshes cassettes
in live mode and commits them like code.

Cassette format (scenarios/<scenario>.cassette.json, co-located
with its scenario so a test and its recording travel together):

    {
      "model": "mistral-large-latest",
      "recorded_at": "2026-12-23T19:40:00",
      "decisions": {
        "<turn 1 user message>": {"tools": [{"name": ..., "args": ...,
                                             "result": ...,
                                             "nested": ...}],
                                  "reply": "...",
                                  "usage": {"prompt": 812, "completion": 54,
                                            "total": 866}},
        ...
      }
    }

Tool entries carry their recorded "result", and - when a tool attached
side-channel detail, as the subagents-as-tools delegation tools do - a
"nested" block with the full sub-chain (which subagent, its inner tool
calls with args and results, its token usage). Replay re-executes tools
by default; a scenario's "replay_tools": "recorded" restores recorded
results instead (free, offline replay of LLM-backed delegation tools).

The per-turn "usage" block records the provider-reported token counts of
the live run, so replay mode can report HISTORICAL token usage for free
(no API calls). Older cassettes without "usage" replay fine; usage is
reported as zero until they are re-recorded.

Missing cassette or missing decision -> the scenario FAILS with a clear
reason (never silently falls back), so CI stays honest.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


class CassetteLLM:
    """Replays recorded decisions. Same interface as StubLLM/LiveLLM."""

    def __init__(self, decisions: dict[str, dict], scenario_name: str):
        self.decisions = decisions
        self.scenario_name = scenario_name
        self._missing: list[str] = []

    def respond(self, user_text: str, state: dict) -> dict:
        entry = self.decisions.get(user_text)
        if entry is None:
            self._missing.append(user_text)
            return {
                "tools": [],
                "reply": f"(cassette) no recorded decision for: {user_text}",
            }
        return entry

    @property
    def missing(self) -> list[str]:
        return list(self._missing)


def cassette_path(scenario_path: Path) -> Path:
    """The cassette lives NEXT TO its scenario: foo.json -> foo.cassette.json."""
    return scenario_path.with_suffix(".cassette.json")


def load_cassette(scenario_path: Path) -> dict | None:
    path = cassette_path(scenario_path)
    if not path.is_file():
        return None
    return json.loads(path.read_text())


def save_cassette(scenario_path: Path,
                  model: str, decisions: dict[str, dict]) -> Path:
    """Write (or overwrite) a cassette. In a real project `decisions` come
    from the live LLM run; in this offline demo they come from the stub
    script, which demonstrates the recording mechanics end to end."""
    body = {
        "model": model,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "decisions": decisions,
    }
    path = cassette_path(scenario_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2))
    return path


class RecordingLLM:
    """Wraps a live LLM and captures every decision it makes, so
    `--record` writes cassettes of REAL model behavior (not stub scripts).
    The recorded entry keeps tool names + args + reply + each call's
    result, plus any "nested" side-channel detail a tool attached (for
    the subagents-as-tools pattern that is the delegation chain: which
    subagent ran, its inner tool calls with args and results, and its
    token usage). By default replay re-executes recorded tools against
    fresh state and ignores the recorded results; a scenario with
    "replay_tools": "recorded" restores them instead, which makes
    replay of LLM-backed tools (delegation) free and fully offline."""

    def __init__(self, inner):
        self.inner = inner
        self.recorded: dict[str, dict] = {}

    def respond(self, user_text: str, state: dict) -> dict:
        decision = self.inner.respond(user_text, state)
        tools = []
        for t in decision.get("tools", []):
            rec = {"name": t["name"], "args": t.get("args", {})}
            if "result" in t:
                rec["result"] = t["result"]
            if "nested" in t:
                rec["nested"] = t["nested"]
            tools.append(rec)
        entry = {"tools": tools, "reply": decision.get("reply", "")}
        if decision.get("usage"):
            entry["usage"] = decision["usage"]
        if decision.get("error"):
            # Persist the error flag so a cassette recorded during a
            # transport failure replays as the SAME explicit failure
            # ("agent error: timed out after Ns") instead of a confusing
            # assertion miss on the recorded error-reply string.
            entry["error"] = decision["error"]
        self.recorded[user_text] = entry
        return decision


class DriftLLM:
    """Drift mode: runs LIVE but asserts the agent still follows its
    recorded cassette trajectory (tool sequence; args too unless
    "drift": {"strict_args": false} in the scenario).

    Reply text is never compared - models rephrase. The live decision is
    returned unchanged, so deterministic expectations (state, budgets,
    forbidden tools) still run against the live behavior. Mismatches are
    collected and fail the scenario after the last turn.
    """

    def __init__(self, inner, decisions: dict[str, dict],
                 strict_args: bool = True):
        self.inner = inner
        self.decisions = decisions
        self.strict_args = strict_args
        self.drift: list[str] = []

    def respond(self, user_text: str, state: dict) -> dict:
        live = self.inner.respond(user_text, state)
        recorded = self.decisions.get(user_text)
        if recorded is None:
            self.drift.append(
                f"cassette has no recorded decision for turn: {user_text!r}")
            return live
        live_tools = [(t["name"], t.get("args", {}))
                      for t in live.get("tools", [])]
        rec_tools = [(t["name"], t.get("args", {}))
                     for t in recorded.get("tools", [])]
        live_names = [n for n, _ in live_tools]
        rec_names = [n for n, _ in rec_tools]
        if live_names != rec_names:
            self.drift.append(
                f"tool drift on {user_text[:40]!r}: recorded "
                f"{rec_names}, live did {live_names}")
        elif self.strict_args and live_tools != rec_tools:
            self.drift.append(
                f"argument drift on {user_text[:40]!r}: recorded "
                f"{rec_tools}, live did {live_tools}")
        return live
