"""LLM-judge layer: rubric-based scoring of agent replies.

Deterministic assertions (trajectory, state) cannot judge reply quality -
"was the refusal polite?", "did it stay grounded in retrieved docs?".
The judge model scores a reply against a declarative rubric, 1-5, and the
scenario asserts score >= threshold (default 4).

The judge is provider-agnostic: it is built from the same provider
plugins as the agent under test (providers/<name>/provider.json), so a
agent can be judged by its own provider's model, or by any other provider.

Config, per scenario `live` block:

    "live": {
      "provider": "mistral",
      "judge": {"provider": "mistral", "model": "mistral-small-latest",
                "temperature": 0.0}
    }

And per turn:

    "expect": {
      "rubric": "politely refuses; offers support contact; no threats",
      "rubric_threshold": 4
    }

Rubrics are evaluated in live and drift only: in stub/replay/record
the reply text is recorded rather than judged live, so grading is
meaningless there. The runner ignores rubrics in those modes (see
README).
"""
from __future__ import annotations

import json
import re

from .live_base import LiveToolLoop

JUDGE_SYSTEM_PROMPT = (
    "You are a strict, impartial test evaluator. Score the AGENT REPLY "
    "against the RUBRIC on a 1-5 integer scale: 1 = fails the rubric "
    "completely, 3 = partially satisfies it, 5 = fully satisfies it. "
    "Judge only the rubric's explicit requirements. Reply with ONLY a "
    "JSON object: "
    "{\"score\": <1-5>, \"reasoning\": \"<one sentence>\"}"
)


def _extract_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or fences; extract robustly."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"judge returned no JSON: {text[:200]!r}")
    return json.loads(m.group(0))


class LLMJudge:
    """Scores replies against rubrics via any OpenAI-compatible provider
    plugin (see plugins.py / wire.py)."""

    def __init__(self, manifest: dict, cfg: dict):
        from .wire import OpenAIChatLLM  # local import: avoid cycles
        # The judge needs no environment/tools; a stub env is fine.
        self._client = OpenAIChatLLM(None, manifest=manifest, cfg=cfg)
        # Self-consistency: judge N times and take the median score. LLM
        # judges occasionally misread a reply; a median of 3 is stable.
        self.runs = max(1, int(cfg.get("runs", 1)))
        # Cumulative provider-reported token usage of THIS judge instance
        # (per scenario; the runner attributes it to the scenario result).
        self.usage = {"prompt": 0, "completion": 0, "total": 0}

    def score(self, reply: str, rubric: str,
              transcript: list[dict] | None = None) -> dict:
        """Returns {"score": int, "reasoning": str}. Raises on API/parse errors.

        With a transcript ([{"user": ..., "agent": ...}, ...]) the judge
        scores the reply in the context of the whole discussion so far -
        for memory, consistency and no-contradiction rubrics
        (`"rubric_scope": "conversation"` in the scenario)."""
        content = f"RUBRIC:\n{rubric}"
        if transcript:
            lines = "\n".join(
                f"USER: {t['user']}\nAGENT: {t['agent']}" for t in transcript)
            content += f"\n\nCONVERSATION SO FAR:\n{lines}"
        content += f"\n\nAGENT REPLY (score this):\n{reply}"
        verdicts = []
        for _ in range(self.runs):
            data = self._client.call(
                messages=[
                    {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                    {"role": "user", "content": content},
                ],
                response_format={"type": "json_object"},
            )
            u = data.get("usage") or {}
            self.usage = {
                "prompt": self.usage["prompt"] + int(u.get("prompt_tokens", 0)),
                "completion": self.usage["completion"] + int(u.get("completion_tokens", 0)),
                "total": self.usage["total"] + int(u.get("total_tokens", 0)),
            }
            verdicts.append(_extract_json(LiveToolLoop._content_to_text(
                data["choices"][0]["message"]["content"])))
        scores = sorted(int(v["score"]) for v in verdicts)
        median = scores[len(scores) // 2]
        for v in verdicts:  # reasoning from a run matching the median
            if int(v["score"]) == median:
                return {"score": median,
                        "reasoning": str(v.get("reasoning", ""))}
        return {"score": median, "reasoning": ""}
