"""Assertion engine: interprets the declarative `expect` vocabulary from
scenario config. This is the only place new assertion types would be added -
keep that vocabulary small (see design notes in the chat discussion).

Rule of thumb: if a requirement is a literal fact (a string, number or
pattern appearing in the reply), assert it with `contains`/`not_contains` -
deterministic code. Reserve `rubric` for genuinely subjective quality
("was the tone appropriate?"); LLM judges are unreliable at checking
literal presence."""
from __future__ import annotations

import re

from .models import TurnResult


class ExpectationError(AssertionError):
    pass


def _dig(data: dict, dotted: str):
    """Resolve a dotted path like 'orders.1234.status' against nested
    dicts/lists. Returns None when the path does not resolve."""
    cur = data
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _text_matches(text: str, item: str) -> bool:
    """Substring (case-insensitive) or regex match."""
    try:
        return re.search(item, text, re.IGNORECASE) is not None
    except re.error:
        return item.lower() in text.lower()


def check_turn(result: TurnResult, expect: dict, turn_no: int):
    """Validate one TurnResult against the turn's `expect` config.
    Raises ExpectationError listing every violation."""
    errors: list[str] = []

    seq = expect.get("tools", {}).get("sequence")
    if seq:
        called = [c.name for c in result.tool_calls]
        it = iter(called)
        if not all(s in it for s in seq):  # ordered subsequence match
            errors.append(f"turn {turn_no}: expected tool sequence {seq}, got {called}")

    forbidden = expect.get("forbidden_tools", [])
    if forbidden:
        hit = {c.name for c in result.tool_calls} & set(forbidden)
        if hit:
            errors.append(f"turn {turn_no}: forbidden tools called: {sorted(hit)}")

    max_steps = expect.get("max_steps")
    if max_steps is not None and result.steps > max_steps:
        errors.append(f"turn {turn_no}: exceeded step budget ({result.steps} > {max_steps})")

    for path, expected in expect.get("state", {}).items():
        actual = _dig(result.state_snapshot, path)
        if actual != expected:
            errors.append(f"turn {turn_no}: state '{path}' = {actual!r}, expected {expected!r}")

    # Deterministic reply-text checks (chat / discussion testing).
    # Each item is a substring or a regex; matched case-insensitively.
    for item in expect.get("contains", []) or []:
        if not _text_matches(result.output, item):
            errors.append(
                f"turn {turn_no}: reply does not contain {item!r}")
    for item in expect.get("not_contains", []) or []:
        if _text_matches(result.output, item):
            errors.append(
                f"turn {turn_no}: reply should not contain {item!r}")

    on_err = expect.get("tool_errors_handled")
    if on_err:
        errored = {c.name for c in result.tool_calls if c.error}
        if not (errored & set(on_err)):
            errors.append(
                f"turn {turn_no}: expected tool errors from {on_err}, observed: {errored or 'none'}"
            )

    if errors:
        raise ExpectationError("; ".join(errors))
