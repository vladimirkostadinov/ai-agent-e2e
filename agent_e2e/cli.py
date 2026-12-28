"""CLI entry point: python3 run.py ... or python3 -m agent_e2e ...

Test authors interact only with this module's flags and with the JSON
files; they never edit any code."""
from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path

from .config import load_config
from .runner import load_scenarios, record_scenario, run_all

# Base directory = the project root the CLI is invoked from (cwd), so the
# package can also be pip-installed later without changing behavior.
BASE_DIR = Path.cwd()
SCENARIO_DIR = BASE_DIR / "scenarios"
AGENTS_DIR = BASE_DIR / "agents"
PROVIDERS_DIR = BASE_DIR / "providers"
TEMPLATES_DIR = BASE_DIR / "templates"

def init_template(scenario_dir: Path) -> int:
    """Copy the declarative scenario template (templates/scenario.json)
    into the scenarios directory. The template is user-editable config,
    not framework code, so it can showcase your own tools and seed data."""
    scenario_dir.mkdir(exist_ok=True)
    path = scenario_dir / "new_scenario.json"
    template_path = TEMPLATES_DIR / "scenario.json"
    if template_path.is_file():
        path.write_text(template_path.read_text())
    else:
        # generic fallback if the templates dir is absent: structure only,
        # no domain data
        skeleton = {
            "name": "new_scenario",
            "tags": ["smoke"],
            "env": {"seed": {}},
            "stub_script": {},
            "turns": [{"user": "Your user message here",
                       "expect": {"tools": {"sequence": []},
                                  "forbidden_tools": [],
                                  "state": {}}}],
        }
        path.write_text(json.dumps(skeleton, indent=2))
    print(f"  wrote {path}")
    print("\nEdit this JSON to write your test. No code required.")
    return 0


def _init_from_template(template: str, dest: Path, next_steps: str,
                        name_key: str | None = None,
                        name: str | None = None) -> int:
    """Copy a declarative template into the project. Templates are
    user-editable config, not framework code. When the template carries
    a "name" (provider, environment), rewrite it to the folder name the
    user chose - a stale "new_provider" name would otherwise shadow the
    folder name in provider discovery."""
    template_path = TEMPLATES_DIR / template
    if not template_path.is_file():
        print(f"Missing template: {template_path}")
        print("The templates/ folder ships with the project; do not delete it.")
        return 2
    dest.parent.mkdir(parents=True, exist_ok=True)
    if name_key and name:
        data = json.loads(template_path.read_text())
        data[name_key] = name
        dest.write_text(json.dumps(data, indent=2) + "\n")
    else:
        dest.write_text(template_path.read_text())
    print(f"  wrote {dest}")
    print(next_steps)
    return 0


def init_agent(name: str) -> int:
    """--init-agent: scaffold agents/<name>/agent.json with every
    descriptor field present (deployed AND definition-driven)."""
    return _init_from_template(
        "agent.json", AGENTS_DIR / name / "agent.json",
        "\nTwo modes: keep \"driver\": \"http\" and set \"url\" for a deployed"
        "\nservice, or remove driver/url for a definition-driven agent"
        "\n(system_prompt + tools + knowledge run in-process via the"
        "\nscenario's live.provider). \"tools\" lists the declared toolset"
        "\n- it matches the starter environment's example_tool; set null to"
        "\nallow every registered tool. Scenarios reference it with"
        f"\n\"agent\": \"{name}\".")


def init_provider(name: str) -> int:
    """--init-provider: scaffold providers/<name>/provider.json with
    every manifest field (wire, defaults, auth schemes)."""
    return _init_from_template(
        "provider.json", PROVIDERS_DIR / name / "provider.json",
        "\nSet defaults.endpoint, defaults.model and the auth scheme -"
        "\nthe token is read from the named ENV VAR at call time, never"
        f"\nstored here. Scenarios opt in with \"live\": {{\"provider\": \"{name}\"}}.",
        name_key="name", name=name)


# Starter tools.py written by --init-env: an environment is inert
# without register(env), so the scaffold includes one example tool end
# to end (registration + implementation). Replace it with real tools.
_ENV_TOOLS_PY = '''"""Local tools for this agent.

The runner imports this file and calls register(env) when a scenario
names this agent. Every tool registered here must ALSO have a JSON
schema in agents/<name>/*.json - the model only sees tools that both
exist here and have a schema.
"""


def register(env):
    env.register("example_tool", example_tool)


def example_tool(value):
    """Double a number - replace with your real tool."""
    return {"result": value * 2}
'''


def init_env(name: str) -> int:
    """--init-env: scaffold agents/<name>/environment/ (manifest + a
    starter tools.py, since one without the other cannot run)."""
    env_dir = AGENTS_DIR / name / "environment"
    rc = _init_from_template(
        "environment.json", env_dir / "environment.json",
        "\nReplace example_tool in tools.py with your real tools and"
        "\ngive each one a JSON schema in agents/<name>/*.json (see the"
        "\nunitconv agent for a complete example).",
        name_key="name", name=name)
    tools_path = env_dir / "tools.py"
    if rc == 0 and not tools_path.is_file():
        tools_path.write_text(_ENV_TOOLS_PY)
        print(f"  wrote {tools_path}")
    return rc


def _write_reports(report: dict, out_paths: list, default_format: str) -> None:
    """One run builds the report once; every --out file is written from
    it, so asking for JSON + JUnit never costs a second run (or a second
    round of tokens in live mode). Shared by test runs and --record:
    a record run is a test run that also writes cassettes, so it exports
    the same way. Each file's format comes from its extension
    (run.json; run.xml or run.junit both mean JUnit), or from
    default_format (--format) for files without one."""
    from .exporters import write_report
    for out_path in out_paths:
        out = Path(out_path)
        suffix = out.suffix.lower()
        fmt = ("junit" if suffix in (".xml", ".junit") else
               "json" if suffix == ".json" else default_format)
        write_report(report, out, fmt)
        print(f"  report written to {out_path}")


def _tok_bracket(tok: dict) -> str:
    """Per-scenario token annotation for console lines, e.g.
    '[agent 1,324 tokens, judge 894 tokens]'. The unit is spelled out
    ('token' only for exactly 1); empty when there is nothing to show.
    The report files carry the same numbers under their 'tokens' keys,
    so parsers never read the console."""
    agent_tok = int((tok.get("agent") or {}).get("total", 0))
    judge_tok = int((tok.get("judge") or {}).get("total", 0))
    if not (agent_tok or judge_tok):
        return ""
    parts = []
    for label, value in (("agent", agent_tok), ("judge", judge_tok)):
        if value:
            unit = "token" if value == 1 else "tokens"
            parts.append(f"{label} {value:,} {unit}")
    return f"  [{', '.join(parts)}]"


def _live_progress():
    """Thread-safe live console progress for --parallel runs.

    One aligned line per scenario completion, in completion order, with
    the failure reason printed immediately; token counts ride along so
    the line carries everything the final summary would. Because each
    line already shows status, seconds, tokens and cassette state, the
    summary block afterwards does not repeat the per-scenario lines in
    progress mode - it keeps only totals, so nothing is printed twice.
    Serial and single-scenario runs are untouched. "start" events are
    ignored on purpose: what is still in flight is simply "total minus
    the lines you have seen"."""
    lock = threading.Lock()
    state = {"done": 0, "total": 0, "width": 0}

    def emit(ev: dict) -> None:
        with lock:
            kind = ev.get("type")
            if kind == "begin":
                state["total"] = ev.get("total", 0)
                names = ev.get("names") or []
                state["width"] = max((len(n) for n in names), default=8)
                if state["total"] >= 2:
                    print(f"  {state['total']} scenario(s) with "
                          f"{ev.get('workers', 1)} worker(s) - progress "
                          f"in completion order", flush=True)
            elif state["total"] < 2:
                return  # one (or zero) scenario: the summary block suffices
            elif kind == "done":
                state["done"] += 1
                status = ev.get("status")
                name = ev.get("scenario", "")
                line = (f"  [{state['done']}/{state['total']}] {status}  "
                        f"{name:<{state['width']}s} "
                        f"{(ev.get('seconds') or 0):.1f}s")
                if ev.get("cassette"):
                    line += f"  cassette={ev['cassette']}"
                line += _tok_bracket(ev.get("tokens") or {})
                print(line, flush=True)
                if status == "FAIL" and ev.get("reason"):
                    print(f"         reason: {ev['reason']}", flush=True)

    return emit


def main() -> int:
    try:
        return _main()
    except ValueError as e:
        # Project-level errors (broken JSON in the scenarios tree,
        # unknown provider/suite config) print cleanly instead of
        # a traceback; per-scenario ValueErrors are already caught
        # by run_scenario and reported as FAILs.
        print(f"error: {e}", file=sys.stderr)
        return 2


def _main() -> int:
    p = argparse.ArgumentParser(
        prog="ai-agent-e2e",
        description="Config-driven E2E test runner for AI agents",
    )
    p.add_argument("--mode", default=None,
                   help="mode defined in config.json (default: stub, or the suite's mode)")
    p.add_argument("--suite", default=None,
                   help="run a suite from config.json (scenarios with matching \"suite\" field)")
    p.add_argument("--tag", default=None, action="append",
                   help="filter scenarios by tag; a comma-separated list "
                        "requires ALL listed tags (narrows), repeating --tag "
                        "widens (any filter may match). Each scenario also "
                        "carries its own name as a tag, so --tag <name> "
                        "isolates one scenario")
    p.add_argument("--agent", default=None,
                   help="run only one agent's scenarios (e.g. --agent support)")
    p.add_argument("--parallel", type=int, default=1, metavar="N",
                   help="run up to N scenarios concurrently (threads). "
                        "Biggest win in live/record/drift; the deployed "
                        "agent and provider must tolerate concurrent "
                        "requests - start low and watch for rate limits")
    p.add_argument("--list", action="store_true",
                   help="list scenarios (and suites) and exit")
    p.add_argument("--init-template", action="store_true",
                   help="write scenarios/new_scenario.json template and exit")
    p.add_argument("--init-agent", nargs="?", const="new_agent", default=None,
                   metavar="NAME",
                   help="write agents/NAME/agent.json from templates/agent.json "
                        "and exit (default NAME: new_agent); every descriptor "
                        "field, deployed and definition-driven, is in the "
                        "template")
    p.add_argument("--init-provider", nargs="?", const="new_provider", default=None,
                   metavar="NAME",
                   help="write providers/NAME/provider.json from "
                        "templates/provider.json and exit (default NAME: "
                        "new_provider); wire, defaults and auth schemes are "
                        "all in the template")
    p.add_argument("--init-env", nargs="?", const="new_agent", default=None,
                   metavar="NAME",
                   help="write agents/NAME/environment/ starter "
                        "(environment.json + example tools.py) and exit "
                        "(default NAME: new_agent)")
    p.add_argument("--record", action="store_true",
                   help="record cassettes for scenarios (then replay with --mode replay)")
    p.add_argument("--out", default=None, action="append",
                   help="write report to this file; repeat to write several "
                        "in one run (format per file: .json/.xml extension, "
                        "else --format)")
    p.add_argument("--format", choices=["json", "junit"], default="json",
                   type=str.lower,
                   help="report format for --out files without a recognized "
                        "extension: json (default) or junit XML for CI tools")
    args = p.parse_args()

    if args.parallel < 1:
        print("--parallel must be a positive number of workers (>= 1)")
        return 2

    if args.init_template:
        return init_template(SCENARIO_DIR)
    if args.init_agent is not None:
        return init_agent(args.init_agent)
    if args.init_provider is not None:
        return init_provider(args.init_provider)
    if args.init_env is not None:
        return init_env(args.init_env)

    cfg = load_config(BASE_DIR)
    suites = cfg.get("suites", {})

    # A suite = every scenario whose "suite" field matches (explicit
    # --mode still wins over the suite's default mode)
    suite_cfg = None
    mode = args.mode
    if args.suite:
        if args.suite not in suites:
            print(f"Unknown suite '{args.suite}'. Configured suites:")
            for name, s in suites.items():
                print(f"  {name:12s} (mode: {s.get('mode', 'stub')})")
            return 2
        suite_cfg = suites[args.suite]
        mode = mode or suite_cfg.get("mode", "stub")
    mode = mode or "stub"

    # An unknown mode must never run silently (it would fall back to stub
    # behavior and produce fake failures). Fail fast with a helpful hint.
    known_modes = set(cfg.get("modes", {"stub", "replay", "live", "drift"}))
    if mode not in known_modes:
        print(f"Unknown mode '{mode}'. Configured modes: {sorted(known_modes)}")
        if mode == "record":
            print("Hint: --record is a FLAG, not a mode. Use:")
            print("  python3 run.py --suite mistral --record")
        else:
            print(f"Hint: define it in config.json \"modes\" first.")
        return 2

    if args.list:
        print("suites (from config.json):")
        for name, s in suites.items():
            print(f"  {name:12s} (mode: {s.get('mode', 'stub')})")
        if SCENARIO_DIR.is_dir():
            print(f"\nscenarios in {SCENARIO_DIR} (recursive):")
            for path in sorted(SCENARIO_DIR.rglob("*.json")):
                if path.name.endswith(".cassette.json"):
                    continue  # co-located recording, not a scenario
                sc = json.loads(path.read_text())
                if "turns" not in sc:
                    continue  # docs/fixtures may live in the tree
                print(f"  {sc.get('name', '<unnamed>'):40s} "
                      f"suite={sc.get('suite', '-'):8s} "
                      f"agent={sc.get('agent', '-'):8s} "
                      f"tags={sc.get('tags', [])}")
        return 0

    if not SCENARIO_DIR.is_dir() or not list(SCENARIO_DIR.rglob("*.json")):
        print(f"No scenarios found in {SCENARIO_DIR}.")
        print("Start with:  python3 run.py --init-template")
        return 2

    if args.record:
        mode_cfg = cfg.get("modes", {}).get(mode, {"tags": ["*"]})
        default_tags = mode_cfg.get("tags", ["*"])
        mode_tags = (suite_cfg.get("tags", default_tags) if suite_cfg
                     else default_tags)
        scenarios = load_scenarios(SCENARIO_DIR, mode_tags, args.tag,
                                   suite_filter=args.suite,
                                   agent_filter=args.agent)
        if not scenarios:
            print("No scenarios matched; nothing to record.")
            return 2
        print(f"recording cassettes for {len(scenarios)} scenario(s) "
              f"-> next to each scenario (scenarios/*.cassette.json)")

        def _record(s):
            return record_scenario(s, agents_dir=AGENTS_DIR,
                                   providers_dir=PROVIDERS_DIR)

        # Same live-progress contract as normal runs: stream start/done
        # per scenario in completion order, keep the summary block below
        # in scenario order.
        live = _live_progress() if args.parallel > 1 else None
        if live:
            live({"type": "begin", "total": len(scenarios),
                  "workers": min(args.parallel, len(scenarios)) or 1,
                  "names": [s.get("name", "<unnamed>")
                            for s in scenarios]})

        def _tracked_record(s):
            if live:
                live({"type": "start",
                      "scenario": s.get("name", "<unnamed>")})
            r = _record(s)
            if live:
                live({"type": "done", **r})
            return r

        if args.parallel > 1 and len(scenarios) > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            with ThreadPoolExecutor(max_workers=args.parallel) as pool:
                results = [None] * len(scenarios)
                futures = {pool.submit(_tracked_record, s): i
                           for i, s in enumerate(scenarios)}
                for fut in as_completed(futures):
                    results[futures[fut]] = fut.result()
        else:
            results = [_tracked_record(s) for s in scenarios]
        ok = sum(1 for r in results if r["status"] == "PASS")
        # Progress mode already printed every scenario line (status,
        # seconds, cassette, reason) as it completed, so the summary
        # keeps only the total - nothing is printed twice. Serial runs
        # keep the full block.
        if not (live and len(results) >= 2):
            for r in results:
                print(f"  [{r['status']}] {r['scenario']}  cassette={r.get('cassette')}")
                if r["status"] == "FAIL":
                    print(f"         reason: {r['reason']}")
        print(f"  {ok}/{len(results)} recorded")
        # --record honors --out too: a record run IS a test run (it
        # asserts every scenario before writing the cassette), so it
        # exports the same report shape. threshold mirrors the exit
        # code exactly: every scenario green (skips excluded from the
        # rate, as in run_all).
        if args.out:
            skipped = sum(1 for r in results if r["status"] == "SKIP")
            run_ = len(results) - skipped

            def _sum(field: str) -> dict:
                agg = {"prompt": 0, "completion": 0, "total": 0}
                for r in results:
                    for k, v in (r.get("tokens", {}).get(field) or {}).items():
                        agg[k] = agg.get(k, 0) + int(v or 0)
                return agg

            _write_reports({
                "mode": "record",
                "total": len(results),
                "passed": ok,
                "failed": len(results) - ok - skipped,
                "skipped": skipped,
                "pass_rate": round(ok / run_, 3) if run_ else 1.0,
                "pass_rate_min": 1.0,
                "results": results,
                "threshold_met": ok == len(results),
                "tokens": {"agent": _sum("agent"), "judge": _sum("judge")},
            }, args.out, args.format)
        return 0 if ok == len(results) else 1

    # --parallel runs stream live progress while scenarios are in
    # flight, so the banner goes out first; serial runs keep the old
    # banner-after-run shape (and identical output byte for byte).
    live = _live_progress() if args.parallel > 1 else None
    if live:
        print(f"\nai-agent-e2e  mode={mode}")
    report = run_all(SCENARIO_DIR, mode=mode, cfg=cfg, tag_filter=args.tag,
                     agents_dir=AGENTS_DIR, suite=suite_cfg,
                     suite_filter=args.suite, agent_filter=args.agent,
                     providers_dir=PROVIDERS_DIR, parallel=args.parallel,
                     on_event=live)

    if not live:
        print(f"\nai-agent-e2e  mode={report['mode']}")
    if report["total"] == 0:
        print("  (no scenarios matched the given --suite/--agent/--tag filters)")
    # In progress mode each scenario line (status, seconds, tokens,
    # reason) already streamed live; repeating them here would print
    # the whole run twice. Serial runs keep the classic block.
    if not (live and report["total"] >= 2):
        print("-" * 60)
        for r in report["results"]:
            line = f"  [{r['status']}] {r['scenario']}  ({r['seconds']}s)"
            line += _tok_bracket(r.get("tokens") or {})
            print(line)
            if r["status"] == "FAIL":
                print(f"         reason: {r['reason']}")
    print("-" * 60)
    line = (f"  {report['passed']}/{report['total']} passed "
            f"(pass rate {report['pass_rate'] * 100:.0f}%)")
    if report.get("skipped"):
        line += f", {report['skipped']} skipped"
    print(line)
    if report["pass_rate_min"]:
        verdict = "MET" if report["threshold_met"] else "NOT MET"
        print(f"  mode threshold: pass_rate >= {report['pass_rate_min']} -> {verdict}")
    tok = report.get("tokens") or {}
    agent_tok = int((tok.get("agent") or {}).get("total", 0))
    judge_tok = int((tok.get("judge") or {}).get("total", 0))
    if agent_tok or judge_tok:
        parts = []
        if agent_tok:
            a = tok["agent"]
            parts.append(f"agent {agent_tok:,} "
                         f"(in {a.get('prompt', 0):,} / out {a.get('completion', 0):,})")
        if judge_tok:
            parts.append(f"judge {judge_tok:,}")
        print(f"  tokens: {'; '.join(parts)}" + (
            "  (recorded usage from cassettes)" if report["mode"] == "replay"
            else ""))

    # One run builds the report once; every --out file is written from it,
    # so asking for JSON + JUnit never costs a second run (or a second
    # round of tokens in live mode).
    _write_reports(report, args.out or [], args.format)

    return 0 if report["failed"] == 0 and report["threshold_met"] else 1


if __name__ == "__main__":
    sys.exit(main())
