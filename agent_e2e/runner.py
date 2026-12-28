"""Scenario runner: loads scenario files, applies mode/tag gating from
config.json, executes scenarios and builds the JSON report."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .assertions import ExpectationError, check_turn
from .cassette import CassetteLLM, cassette_path, load_cassette


def _delegation_context(result) -> str:
    """Failure context from the turn's trajectory: which tools ran and,
    for delegation tools, which subagent answered what. Kept to one
    line; cassettes hold the full chain."""
    parts = []
    for t in result.trajectory:
        line = t.get("name", "?")
        nested = t.get("nested") or []
        if nested:
            n = nested[0]
            reply = ""
            res = t.get("result")
            if isinstance(res, dict) and isinstance(res.get("reply"), str):
                reply = "; replied: " + repr(res["reply"][:80])
            inner = [it.get("name", "?") for it in n.get("tools", [])]
            line += (f" -> {n.get('subagent', '?')}"
                     f" (inner: {', '.join(inner) or 'none'}{reply})")
        parts.append(line)
    return "; ".join(parts)


def _check_rubrics(result, expect: dict, turn_no: int, judge,
                   transcript: list[dict] | None = None) -> None:
    """Evaluate `expect.rubric` with the LLM judge (live and drift only,
    never record/replay; the judge must also be configured).
    `rubric_threshold` defaults to 4; judge errors fail the scenario.
    `"rubric_scope": "conversation"` scores the reply against the whole
    discussion so far (memory, consistency, no contradictions)."""
    rubric = expect.get("rubric")
    if not rubric or judge is None:
        return
    rubrics = rubric if isinstance(rubric, list) else [rubric]
    threshold = expect.get("rubric_threshold", 4)
    scope = expect.get("rubric_scope", "reply")
    for r in rubrics:
        verdict = judge.score(
            result.output, r,
            transcript=transcript if scope == "conversation" else None)
        if verdict["score"] < threshold:
            raise ExpectationError(
                f"turn {turn_no}: rubric score {verdict['score']} < "
                f"{threshold} - {verdict['reasoning']}"
            )
from .driver import AgentDriver

from .llm import StubLLM
from .schemas import load_tool_schemas
from .plugins import build_live_llm, discover_providers
from .registry import (build_environment, load_agent_config,
                       load_agent_knowledge)


def _build_llm(scenario: dict, mode: str, record: bool,
               scenario_path: Path, env, system_prompt: str | None = None,
               cfg: dict | None = None,
               schemas: dict[str, dict] | None = None,
               providers_dir: Path | None = None,
               agent_cfg: dict | None = None):
    cfg = cfg or {}
    schemas = schemas if schemas is not None else {}
    agent_cfg = agent_cfg or {}
    name = scenario.get("name", "<unnamed>")
    if record:
        # Recording mode: in a real project this is the LiveLLM; the demo
        # records the stub script's decisions to show the mechanics offline.
        return StubLLM(script=scenario.get("stub_script", {}))
    if mode in ("live", "drift"):
        # Deployed-agent mode: the agent under test is a running HTTP
        # service (agents/<name>/agent.json with "driver": "http").
        # A scenario "live.url" overrides the agent's default endpoint.
        if agent_cfg.get("driver") == "http":
            from .http_agent import HttpAgentLLM
            live_cfg = dict(scenario.get("live", {}))
            http = HttpAgentLLM(
                url=live_cfg.get("url") or agent_cfg["url"],
                message_field=agent_cfg.get("request_message_field", "message"),
                reply_field=agent_cfg.get("response_reply_field", "reply"),
                tool_calls_field=agent_cfg.get(
                    "response_tool_calls_field", "tool_calls"),
                usage_field=agent_cfg.get("response_usage_field", "usage"),
                headers=agent_cfg.get("headers"),
                # Request timeout: agents/<name>/agent.json "timeout_s" pins
                # it per agent; config.json "defaults.timeout_s" is the
                # project-wide fallback; 120s otherwise.
                timeout_s=(agent_cfg.get("timeout_s")
                           or (cfg.get("defaults") or {}).get("timeout_s")
                           or 120),
            )
            if mode == "drift":
                from .cassette import DriftLLM
                cassette = load_cassette(scenario_path)
                if cassette is None:
                    raise FileNotFoundError(
                        f"no cassette next to scenario '{name}' "
                        f"({cassette_path(scenario_path)}); record one first: "
                        f"--record")
                strict = scenario.get("drift", {}).get("strict_args", True)
                return DriftLLM(http, cassette.get("decisions", {}), strict)
            return http
        live_cfg = dict(scenario.get("live", {}))
        provider = live_cfg.get("provider", "mistral")
        manifests = discover_providers(providers_dir)
        if provider not in manifests:
            raise ValueError(
                f"unknown provider '{provider}'; available plugins: "
                f"{sorted(manifests) or 'none - add providers/<name>/'}")
        manifest = manifests[provider]
        merged = dict(manifest.get("defaults", {}))
        merged.update(live_cfg)  # scenario wins over manifest defaults
        if system_prompt and "system_prompt" not in merged:
            merged["system_prompt"] = system_prompt
        merged["max_steps"] = scenario.get("budget", {}).get("max_steps", 10)
        live = build_live_llm(manifest, env, merged, schemas)
        if mode == "drift":
            from .cassette import DriftLLM
            cassette = load_cassette(scenario_path)
            if cassette is None:
                raise FileNotFoundError(
                    f"no cassette next to scenario '{name}' "
                    f"({cassette_path(scenario_path)}); record one first: "
                    f"--record")
            strict = scenario.get("drift", {}).get("strict_args", True)
            return DriftLLM(live, cassette.get("decisions", {}), strict)
        return live
    if mode == "replay":
        cassette = load_cassette(scenario_path)
        if cassette is None:
            raise FileNotFoundError(
                f"no cassette next to scenario '{name}' "
                f"({cassette_path(scenario_path)}); record one first "
                f"with --record"
            )
        return CassetteLLM(cassette.get("decisions", {}), name)
    return StubLLM(script=scenario.get("stub_script", {}))


def run_scenario(scenario: dict, mode: str, defaults: dict,
                  agents_dir: Path | None = None,
                  record: bool = False,
                  cfg: dict | None = None,
                  providers_dir: Path | None = None,
                  wrap_llm=None,
                  judge_enabled: bool = True) -> dict:
    name = scenario.get("name", "<unnamed>")
    run_cfg = cfg or {}
    started = time.time()
    agents_dir = agents_dir or Path("agents")
    scenario_path = Path(scenario.get("_path", scenario.get("name", "x") + ".json"))
    # Token accounting must exist even when a turn FAILS mid-run, so the
    # report always carries usage (partial usage for failures is correct:
    # it is what the provider billed before the expectation broke).
    tokens = {"prompt": 0, "completion": 0, "total": 0}
    judge = None
    try:
        # Live-only scenarios (no stub_script) have nothing to run in stub
        # mode: SKIP them instead of failing, so CI stays meaningful.
        if mode == "stub" and not scenario.get("stub_script"):
            return {"scenario": name, "status": "SKIP", "reason": None,
                    "seconds": 0.0}
        env = build_environment(agents_dir, scenario)
        agent_name = scenario.get("agent")
        agent_cfg = (load_agent_config(agents_dir, agent_name)
                     if agent_name else {})
        system_prompt = agent_cfg.get("system_prompt")
        if agent_name:
            for key, heading in (("knowledge", "Knowledge"),
                                 ("skills", "Skills")):
                block = load_agent_knowledge(agents_dir / agent_name,
                                             agent_cfg, key=key)
                if block:
                    system_prompt = (system_prompt or "") + (
                        f"\n\n# {heading}\n\n" + block)
        schemas = (load_tool_schemas(agents_dir / agent_name)
                   if agent_name else {})
        llm = _build_llm(scenario, mode, record, scenario_path, env,
                         system_prompt=system_prompt, cfg=run_cfg,
                         schemas=schemas,
                         providers_dir=providers_dir,
                         agent_cfg=agent_cfg)
        if wrap_llm is not None:
            llm = wrap_llm(llm)
        budget = scenario.get("budget", {}).get(
            "max_steps", defaults.get("max_steps", 10)
        )
        driver = AgentDriver(env, llm, max_steps=budget,
                             replay_tools=scenario.get(
                                 "replay_tools", "re-execute"))
        judge = None
        # Judge config precedence: provider manifest defaults <- config.json
        # top-level "judge" <- scenario "live.judge" (most specific wins).
        # The global block lets a project pin ONE judge model (e.g. a
        # larger model than the agent's, to avoid self-grading bias)
        # without repeating it in every scenario.
        global_judge = dict((run_cfg or {}).get("judge", {}))
        scen_judge = scenario.get("live", {}).get("judge") or {}
        # The judge runs in live and drift only - never in record
        # (a record run captures; deterministic expectations still run,
        # but rubric scoring waits for live/drift) or stub/replay.
        if (judge_enabled and mode in ("live", "drift")
                and (global_judge or scen_judge)):
            from .judge import LLMJudge
            judge_cfg = {**global_judge, **scen_judge}
            jprovider = judge_cfg.pop("provider", "mistral")
            manifests = discover_providers(providers_dir)
            if jprovider not in manifests:
                raise ValueError(
                    f"unknown judge provider '{jprovider}'; available: "
                    f"{sorted(manifests)}")
            jmanifest = manifests[jprovider]
            jcfg = dict(jmanifest.get("defaults", {}))
            jcfg.update(judge_cfg)
            judge = LLMJudge(jmanifest, jcfg)
        transcript: list[dict] = []
        for i, turn in enumerate(scenario.get("turns", []), start=1):
            user_msg = turn.get("user", "")
            result = driver.send(user_msg)
            if result.error:
                # A transport/API error (timeout, HTTP 5xx after retries,
                # provider outage, max_steps exceeded) FAILs the scenario
                # with its own reason. Without this, assertions would run
                # against an error-reply string and report something
                # misleading like "reply does not contain 'Sofia'".
                raise ExpectationError(
                    f"turn {i}: agent error: {result.error}")
            expect = turn.get("expect", {})
            try:
                check_turn(result, expect, i)
                _check_rubrics(result, expect, i, judge, transcript)
            except ExpectationError as e:
                ctx = _delegation_context(result)
                if ctx:
                    # Name the delegation chain on failure: "which
                    # subagent ran, what did it reply" is the first
                    # question a FAILing multi-agent scenario raises.
                    raise ExpectationError(f"{e} [tools: {ctx}]")
                raise
            transcript.append({"user": user_msg, "agent": result.output})
            t = result.tokens or {}
            tokens = {k: tokens[k] + int(t.get(k, 0))
                      for k in ("prompt", "completion", "total")}
        if isinstance(llm, CassetteLLM) and llm.missing:
            raise ExpectationError(
                f"cassette missing decisions for: {llm.missing}"
            )
        from .cassette import DriftLLM
        if isinstance(llm, DriftLLM) and llm.drift:
            raise ExpectationError("; ".join(llm.drift))
        status, reason = "PASS", None
    except (ExpectationError, NotImplementedError, KeyError,
            FileNotFoundError, ValueError) as e:
        status, reason = "FAIL", str(e)
    return {"scenario": name, "status": status, "reason": reason,
            "seconds": round(time.time() - started, 3),
            "tokens": {"agent": tokens,
                       "judge": dict(getattr(judge, "usage", {}) or {})}}


def record_scenario(scenario: dict,
                     agents_dir: Path | None = None,
                     providers_dir: Path | None = None) -> dict:
    """Record a scenario's model decisions as a cassette.

    Scenarios with a `live` block record REAL model decisions: the live
    LLM runs, and every decision it makes is captured (RecordingLLM).
    Stub scenarios record their scripted decisions (offline demo).
    Either way the cassette is what `--mode replay` plays back."""
    from .cassette import RecordingLLM, save_cassette
    name = scenario.get("name", "<unnamed>")
    scenario_path = Path(scenario.get("_path", name + ".json"))
    if scenario.get("live"):
        recorder = RecordingLLM(None)  # placeholder, wrapped below
        def wrap(llm):
            recorder.inner = llm
            return recorder
        result = run_scenario(scenario, "live", {"max_steps": 10},
                               agents_dir=agents_dir,
                               cfg=None,
                               providers_dir=providers_dir,
                               wrap_llm=wrap,
                               judge_enabled=False)
        save_cassette(scenario_path, 
                      model=scenario["live"].get("model", "live"),
                      decisions=recorder.recorded)
    else:
        result = run_scenario(scenario, "stub", {"max_steps": 10},
                              agents_dir=agents_dir, record=True)
        save_cassette(scenario_path,
                      model=scenario.get("live", {}).get("model", "stub"),
                      decisions=scenario.get("stub_script", {}))
    result["cassette"] = "written"
    return result


def scenario_matches_mode(scenario: dict, mode_tags: list[str]) -> bool:
    if "*" in mode_tags:
        return True
    tags = set(scenario.get("tags", []))
    return bool(tags & set(mode_tags))


def _tag_groups(tag_filter: list[str] | str | None) -> list[list[str]] | None:
    """Normalize a --tag filter into alternative tag groups.

    A comma-separated value is ONE group and a scenario must carry ALL
    of its tags (intersection: "--tag a,b" narrows). Repeated --tag
    flags (or a list) are alternative groups and a scenario matching
    ANY group is selected (union)."""
    if tag_filter is None:
        return None
    raw = [tag_filter] if isinstance(tag_filter, str) else list(tag_filter)
    groups = []
    for value in raw:
        if not isinstance(value, str):
            value = ",".join(value)
        toks = [t.strip() for t in value.split(",") if t.strip()]
        if toks:
            groups.append(toks)
    return groups or None


def load_scenarios(scenario_dir: Path, mode_tags: list[str],
                    tag_filter: list[str] | str | None,
                    suite_filter: str | None = None,
                    agent_filter: str | None = None) -> list[dict]:
    # --tag semantics: a comma-separated list requires a scenario to
    # carry EVERY listed tag, so lists narrow the selection the way
    # filters do ("the offline batch, just this member"); repeat --tag
    # to widen again. The per-scenario convention is to also tag each
    # scenario with its own name, so "--tag weather_forecast" isolates
    # a single scenario without a separate --scenario flag.
    tag_groups = _tag_groups(tag_filter)
    scenarios = []
    # Discovery is RECURSIVE: scenarios/ may be organized into
    # subfolders (scenarios/weather/eu/*.json). Folders are pure
    # organization; selection stays suite/tag driven, and cassettes
    # co-locate inside subfolders automatically because a cassette's
    # path derives from its scenario's own path.
    for path in sorted(scenario_dir.rglob("*.json")):
        if path.name.endswith(".cassette.json"):
            continue  # co-located recording, not a scenario
        try:
            sc = json.loads(path.read_text())
        except ValueError as e:
            # Loud, honest failure naming the file: a broken JSON in
            # the tree must not silently vanish from the run.
            raise ValueError(f"invalid JSON in scenario file "
                             f"'{path}': {e}") from e
        if "turns" not in sc:
            # Not a scenario: docs and fixtures may live in the tree.
            continue
        sc["_path"] = str(path)
        # "suite": "global" marks a scenario with no fixed suite home:
        # suite runs select it purely by tag (a suite's tags decide),
        # so one scenario can join several suites - e.g. a
        # best-practice scenario tagged both "multi" and
        # "best_practice" runs with --suite multi AND --suite
        # best_practices.
        if (suite_filter and sc.get("suite") not in
                (suite_filter, "global")):
            continue
        if agent_filter and sc.get("agent") != agent_filter:
            continue
        if not scenario_matches_mode(sc, mode_tags):
            continue
        if tag_groups and not any(
                set(group) <= set(sc.get("tags", [])) for group in tag_groups):
            continue
        scenarios.append(sc)
    return scenarios


def run_all(scenario_dir: Path, mode: str, cfg: dict,
            tag_filter: list[str] | str | None = None,
            suite_filter: str | None = None,
            agent_filter: str | None = None,
            agents_dir: Path | None = None,
            suite: dict | None = None,
            providers_dir: Path | None = None,
            parallel: int = 1,
            on_event=None) -> dict:
    mode_cfg = dict(cfg.get("modes", {}).get(mode, {"tags": ["*"]}))
    # A suite overrides mode gating/threshold for its own scenario set
    if suite:
        if "tags" in suite:
            mode_cfg["tags"] = suite["tags"]
        if "pass_rate_min" in suite:
            mode_cfg["pass_rate_min"] = suite["pass_rate_min"]
    mode_tags = mode_cfg.get("tags", ["*"])
    scenarios = load_scenarios(scenario_dir, mode_tags, tag_filter,
                               suite_filter, agent_filter)

    def _run(s: dict) -> dict:
        return run_scenario(s, mode, cfg.get("defaults", {}),
                             agents_dir=agents_dir,
                             cfg=cfg,
                             providers_dir=providers_dir)

    # --parallel N: scenarios are independent (own agent calls, own
    # cassette, own report entry) and I/O-bound, so threads speed up
    # live/drift/record runs without any dependency. Results are
    # slotted back into input order however completions interleave, so
    # the report and the final console summary stay deterministic.
    # The on_event hook is the async-logging seam: the CLI passes a
    # thread-safe printer that streams "start"/"done" lines live while
    # scenarios are still in flight. The service under test (and any
    # provider rate limits) must tolerate N concurrent requests.
    def _tracked(s: dict) -> dict:
        if on_event:
            on_event({"type": "start",
                      "scenario": s.get("name", "<unnamed>")})
        r = _run(s)
        if on_event:
            on_event({"type": "done", **r})
        return r

    if on_event:
        on_event({"type": "begin", "total": len(scenarios),
                  "workers": min(parallel, len(scenarios)) or 1,
                  "names": [s.get("name", "<unnamed>")
                            for s in scenarios]})
    if parallel > 1 and len(scenarios) > 1:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            # submit + as_completed (instead of pool.map) so each result
            # can be reported the moment it is ready; the futures dict
            # maps back to the input index so order in the report is
            # untouched by completion order.
            results: list = [None] * len(scenarios)
            futures = {pool.submit(_tracked, s): i
                       for i, s in enumerate(scenarios)}
            for fut in as_completed(futures):
                results[futures[fut]] = fut.result()
    else:
        results = [_tracked(s) for s in scenarios]
    skipped = sum(1 for r in results if r["status"] == "SKIP")
    passed = sum(1 for r in results if r["status"] == "PASS")
    run_ = len(results) - skipped
    pass_rate = round(passed / run_, 3) if run_ else 1.0
    min_rate = mode_cfg.get("pass_rate_min", 0.0)

    def _sum(field: str) -> dict:
        agg = {"prompt": 0, "completion": 0, "total": 0}
        for r in results:
            for k, v in (r.get("tokens", {}).get(field) or {}).items():
                agg[k] = agg.get(k, 0) + int(v or 0)
        return agg

    return {
        "mode": mode,
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed - skipped,
        "skipped": skipped,
        "pass_rate": pass_rate,
        "pass_rate_min": min_rate,
        "results": results,
        "threshold_met": pass_rate >= min_rate,
        "tokens": {"agent": _sum("agent"), "judge": _sum("judge")},
    }
