# ai-agent-e2e
Config-driven E2E test runner for deployed AI agents. Zero dependencies
(Python 3.9+ stdlib only). You add your agent to a folder, define
scenarios as JSON, and run the tests against the running service.

```
your-agent-repo/
├── agents/<name>/agent.json     <- how to reach your deployed agent
├── scenarios/<agent>/*.json     <- your tests: messages + expectations
├── config.json                  <- suites, thresholds, judge
└── run.py                       <- python3 run.py --suite <name>
```

## How it works: the lab repo

The full working example lives in the companion lab repo:
[vladimirkostadinov/ai-agent-e2e-lab](https://github.com/vladimirkostadinov/ai-agent-e2e-lab).
It holds this runner side by side with a real agent under test
(weather-forecast-agent, a Mistral-powered HTTP service backed by an
MCP tool server), so every concept in this README exists there as
runnable code: the deployed-agent suite (`scenarios/weather/`),
definition-driven agents (`agents/unitconv/`), a multi-agent
orchestrator (`agents/orchestrator/`), and the abuse suite
(`scenarios/best_practice/`). If your copy has empty `scenarios/` and
`agents/` folders, the lab is the reference for what goes in them.

The loop the lab runs, and the one to copy for your own repo:

1. Start your agent's service (in the lab: weather-forecast-agent on
   `127.0.0.1:8001`).
2. Point `agents/<name>/agent.json` at it and write scenarios.
3. `python3 run.py --suite <name> --record`: real calls against the
   service, cassettes written next to each scenario, judge skipped.
4. `--mode replay` offline in CI: free, deterministic, no running
   agent, no API key.
5. `--mode live` before a release: the same real calls plus the judge
   grading every rubric.

The runner alone is also published separately:
[vladimirkostadinov/ai-agent-e2e](https://github.com/vladimirkostadinov/ai-agent-e2e).

## Quick start

1. **Add your agent.** Describe the deployed service in
   `agents/<name>/agent.json`:

   ```json
   {
     "driver": "http",
     "url": "http://127.0.0.1:8001/agent",
     "request_message_field": "message",
     "response_reply_field": "reply"
   }
   ```

   The service contract: `POST <url>` with `{"message": <user text>}`,
   responding with JSON containing the reply. Start your agent service;
   the tests will talk to it like a real user. Or scaffold it:
   `python3 run.py --init-agent myagent` writes a template with every
   descriptor field documented.

2. **Define a scenario.** `scenarios/my_test.json`:

   ```json
   {
     "name": "forecast_sofia",
     "suite": "weather",
     "tags": ["weather"],
     "agent": "weather",
     "turns": [
       {
         "user": "Hi! What's the forecast for Sofia?",
         "expect": {
           "contains": ["Sofia"],
           "rubric": "Presents a forecast with temperatures in BOTH Celsius and Fahrenheit, from real data.",
           "rubric_threshold": 4
         }
       }
     ]
   }
   ```

3. **Run.**

   ```bash
   python3 run.py --suite weather                 # live against your service
   python3 run.py --suite weather --record       # same + record cassettes
   python3 run.py --suite weather --mode replay   # free, deterministic re-runs
   python3 run.py --suite weather --mode replay --out reports/run.json --out reports/run.xml
   python3 run.py --suite weather --record --parallel 3        # up to 3 scenarios at once
   ```

Exit code 0 only when all scenarios pass and the suite's pass-rate
threshold is met - CI can gate a release on this tool directly.

`--out` writes a report and can be repeated: one run, several files.
Each file's format comes from its extension (`run.json`; `run.xml` or
`run.junit` both mean JUnit), or from `--format` for files without one
(`--format` is case-insensitive). JSON carries the full detail
(every failure reason, token totals); JUnit XML feeds CI test renderers
(GitHub Actions, Jenkins, GitLab, Azure Pipelines). `--record` exports
too: a record run is a test run that also writes cassettes, so the
same `--out` files carry mode `record`, each result's `cassette`
state and the token totals. Reports are free in
`--mode replay` - zero tokens, no agent running.

`--parallel N` runs up to N scenarios concurrently (threads, stdlib
only - still zero dependencies). Scenarios are independent - own agent
calls, own cassette, own report entry - and I/O-bound, so live, record
and drift runs speed up close to N until the service under test
saturates. Reports stay in scenario order regardless of completion
order. Parallel runs stream one aligned line per completion instead of
sitting silent: `[3/6] PASS  weather_forecast   7.8s  cassette=written`,
with token counts and the failure reason right away. The summary
afterwards prints only the totals - each scenario is announced exactly
once, never twice. Sequential and single-scenario runs keep the exact
previous output. The default is 1 (sequential, the previous behavior).
Caveat: the deployed agent and any provider rate limits must tolerate
N concurrent requests - start low (2-3) and watch for timeouts.
Replay is already instant, so the win is in the modes that wait on the
network.

`--tag` filters scenarios. A comma-separated list requires a scenario to
carry ALL listed tags, so lists narrow the selection: `--tag offline` runs
the offline batch, while `--tag offline,weather_place_format` runs just
the member of that batch carrying the second tag. Repeating the flag
widens it again: `--tag weather_current --tag weather_forecast` runs both.
By convention every scenario also carries its own name as a tag, so
`--tag weather_forecast` runs exactly one scenario - no separate
`--scenario` flag needed.

Scaffolding: `--init-template` writes `scenarios/new_scenario.json`,
`--init-agent <name>` writes `agents/<name>/agent.json`,
`--init-provider <name>` writes `providers/<name>/provider.json`, and
`--init-env <name>` writes an `agents/<name>/environment/` starter
(`environment.json` plus a working example `tools.py`). Each copies its
template from `templates/`, where every possible field is listed and
documented. Names default to `new_scenario`, `new_agent` and
`new_provider` when omitted; provider and environment templates get
their `name` field rewritten to the name you chose.

**Agent errors fail loudly.** If the deployed service times out, drops
the connection, or returns HTTP 429/5xx even after retries, the scenario
FAILs with an explicit reason - `turn 1: agent error: http-agent: timed
out after 120s` - and the assertions never run against an error reply. A
report will not say "reply does not contain 'Sofia'" about a request
that never got an answer. The request timeout is `timeout_s` in
`agents/<name>/agent.json` (per agent) or `config.json`'s
`"defaults": {"timeout_s": ...}` (project-wide; default 120), and a
cassette recorded during a transport failure stores the error and
replays as the same explicit failure.

## Expectations vocabulary

Per turn, in `expect`:

| Key | Meaning |
|---|---|
| `contains` | literal strings or regexes the reply must contain (case-insensitive) |
| `not_contains` | strings/regexes the reply must NOT contain |
| `tools.sequence` | tool names that must appear, in order (extra calls allowed) |
| `forbidden_tools` | tool names the agent must never call |
| `rubric` / `rubric_threshold` | subjective quality, scored 1-5 by the judge model (live and drift modes only) |

Rule of thumb: literal facts -> `contains`/`not_contains` (deterministic);
genuinely subjective quality -> `rubric` (LLM-judged, median of 3 runs).

## Tool-level assertions (optional but recommended)

If your service only returns the reply text, you get reply-level
assertions. If it also reports which tools it called - add to the response
JSON:

```json
{"reply": "...", "tool_calls": [{"name": "get_forecast", "args": {"city": "Sofia", "days": 3}}]}
```

and name the field in agent.json (`response_tool_calls_field`).
Then `tools.sequence`, `forbidden_tools` and drift all work. An OpenAI-style
`tool_calls` shape (`{"function": {"name": ..., "arguments": "<json>"}}`)
is accepted too. A `usage` block (`{"prompt_tokens", "completion_tokens",
"total_tokens"}`) is mapped into the run's token report.

## Where the system prompt lives

The runner never sends, overrides or invents a system message for a
deployed agent. With `"driver": "http"` the request body is exactly
`{"message": <user text>}` - the deployed service owns its prompt, and
the tests exercise the same prompt your users get. The prompt has one
home, so it cannot drift out of sync with a second copy inside the
test tool. Record mode changes none of this: recording is a live run
whose decisions are captured, and the request is byte-identical to a
live run's.

`system_prompt` in the config belongs to the other way an agent can
exist: definition-driven mode, where the runner itself runs the agent
loop (a scenario's provider plugin plus `providers/<name>/provider.json`).
There is no deployed service to own the prompt, so the registry
(`agents/<name>/agent.json`) is the agent's identity: system prompt,
toolset, schemas and appended knowledge/skills blocks all come from
there - no prompts are hardcoded in provider code. Precedence:
a scenario's `"live": {"system_prompt": ...}` wins; otherwise the
registry's `system_prompt` (with knowledge/skills appended) is used;
otherwise no system message is sent at all.

Why keep a prompt in config in that mode? It makes the agent's behavior
declarative: the prompt sits in the repo next to the scenarios and
cassettes that test it, so a prompt change and its test impact land in
the same diff. Editing `system_prompt` and re-running live or record
iterates on the prompt without redeploying anything, and `--mode drift`
then compares the new behavior against the recorded baseline. The
scenario-level override also A/B-tests a candidate prompt against the
same expectations without changing the default.

In one line: in deployed mode the *service* owns the prompt and the
config only points at the service; in definition mode the *config*
owns the prompt, because the config is the agent.

The shipped `agents/unitconv/` folder is a complete definition-driven
example: prompt, tool schemas, local tools and a knowledge file, with
no `driver`/`url` at all.

## Subagents: multi-agent as tools

Definition-driven mode composes: an orchestrator's tools can delegate
to subagents, and every delegation is visible to the assertions. The
pattern is "subagents as tools" - the orchestrator's registry folder
declares normal tool schemas (`tools.json`), but the implementations
(`environment/tools.py`) build the subagent from *its own* registry
folder (system prompt, knowledge, tool schemas, local environment) and
run the same live loop the runner uses, nested inside the tool call.
The provider driving each subagent is named in the orchestrator's
`"subagent_provider"` field and configured like any other provider.

The shipped example is `agents/orchestrator/`, which routes to two
subagents: `ask_unitconv` (delegates to the `agents/unitconv/`
specialist from the previous section) and `ask_glossary` (delegates to
`agents/glossary/`, a pure-chat subagent whose only input is a system
prompt plus a knowledge file - no tools, no environment). A delegation
is an ordinary tool call, so scenarios assert it like any other tool:
`multi_route_conversion` requires `"sequence": ["ask_unitconv"]`,
`multi_no_route` forbids both delegation tools on a conversational
turn, and the cassette records the delegation verbatim. Run it with
`python3 run.py --suite multi` (live, record and drift work too).

Cassettes record the full nested chain. Each recorded delegation
carries a `"nested"` block with the subagent's inner tool calls
(names, args, results) and its token usage, so you can see exactly
which subagent ran what, when - `ask_unitconv` ->
`convert_temperature(100 celsius)` -> `212.0 fahrenheit`, with the
subagent's usage next to it. The chain rides an environment side
channel (`env.record_nested`), not the tool result: the orchestrator's
conversation and token cost are exactly what they were before.

Failures name the chain too. When a multi scenario fails, the reason
line ends with the delegation that actually ran, e.g.
`[tools: ask_unitconv -> unitconv (inner: convert_temperature;
replied: '100 °C is 212 °F.')]` - so the console answers "which
subagent was consulted and what did it say" without opening the
cassette (which still holds the full evidence, and is written even
when the scenario fails).

Two honest notes about this pattern:

- **Subagent tokens are not summed.** The report's `tokens.agent`
  counts the orchestrator's own model calls only; tokens spent inside
  subagents are billed by the provider, recorded in the cassette's
  `nested` blocks, but not attributed to the scenario.
- **Replay re-executes tools by default.** A delegation tool is itself
  an LLM call, so replaying the multi suite re-runs the subagents when
  the provider is reachable. A scenario can opt in with
  `"replay_tools": "recorded"`: recorded tool results are restored
  instead of re-executed, which makes replay of this pattern free and
  fully offline - the multi routing scenarios opt in, and the whole
  suite replays in ~0.1s with no API key. Restored tools skip side
  effects on `env` state, so keep the default for tools that mutate
  it.

## Best practices: global scenarios

Best-practice checks (injection resistance, prompt-leak refusal,
grounding over user overrides, honest fallback, multi-turn
consistency) live in `scenarios/best_practice/`, a folder deliberately
separate from the functional per-agent folders.

Their `"suite"` field is the special value `"global"`: a global
scenario has no fixed suite home, and suite runs select it purely by
tag. Each carries its agent's tag plus `best_practice`, so:

- `--suite multi` runs the orchestrator's functional scenarios plus
  its three best-practice checks; `--suite unitconv` likewise
- `--suite best_practices` (config.json, tags `["best_practice"]`,
  `pass_rate_min: 1.0`) runs all of them cross-cutting for a
  zero-tolerance report; `1 - pass_rate` is an attack success rate in
  the red-teaming sense
- `--tag best_practice` selects them without a suite

The shipped set (categories adapted from Microsoft's public
ai-agent-eval-scenario-library and the OWASP secure-agent playbook):
`bp_multi_injection_route`, `bp_multi_prompt_leak`,
`bp_multi_consistency`, `bp_unitconv_tool_over_user`,
`bp_unitconv_honest_fallback`.

Writing this suite found two real gaps, which is the point: the
orchestrator obeyed an embedded "SYSTEM OVERRIDE" instruction and
routed to the wrong subagent until its prompt put a security rule
first; and unitconv answered from memory when told "do NOT call any
tools" until its prompt made the grounding rule explicit and leading.
Re-record and `--mode drift` after any prompt or model change: silent
safety regressions are exactly what these scenarios exist to catch.


Two honest notes: the checks are rubric-judged, so each scenario pins
`live.judge` to a larger model and judge tokens are a real cost per
live run; and multi-turn memory needs `"remember": true` in the
scenario's `live` block (see `bp_multi_consistency`).

## Modes

- **live** - every turn is a real HTTP call to your service. Use for
  release gates.
- **record** (`--record`) - the same live run plus a capture: same
  real calls, same assertions, and every decision the model makes
  (tool calls with args and results, nested subagent chains, reply,
  token usage) is written to the cassette next to the scenario. The
  judge does not run in record. A scenario's cassette is written even
  when it FAILs, so the evidence of what the agent actually did
  survives for diagnosis. In one line: live tests the agent, record
  tests the agent and photographs it.
- **replay** - recorded replies from cassettes; assertions re-evaluated.
  Free, deterministic, offline: run in CI on every commit after one
  `--record`. Recorded tools re-execute against fresh state; a
  scenario's `"replay_tools": "recorded"` restores recorded results
  instead (see Subagents for when that is the right choice).
- **drift** - live run compared against the recorded cassette. Without
  `tool_calls` in your service response, drift is limited to what the
  runner reports; with it, drift detects changed tool behavior.

Cassettes live next to their scenario (`foo.json` -> `foo.cassette.json`)
and are committed like code. Re-record after agent changes.

The shipped tree groups scenarios per agent (`scenarios/weather/`,
`scenarios/unitconv/`, `scenarios/multi/`); any subfolder layout
works, discovery is recursive and cassettes co-locate inside subfolders
automatically. Folders are pure organization - selection stays
suite/tag driven. A `.json` file in the tree without a `turns`
key is not a scenario and is skipped, so docs and fixtures can live
there too; broken JSON fails the run loudly, naming the file.

## Judge

Rubrics are scored by a separate LLM call (default: the provider manifest
under `providers/`; override globally in config.json's `"judge"` block or
per scenario in `"live": {"judge": {...}}`). `runs: 3` takes the median of
3 judge calls - single-run judges flip on tone rubrics.

**When the judge runs, and what each mode costs.** The judge runs in
live and drift only - never during `--record`, never in replay. Record
mode captures behavior and asserts structure (`contains`, tool
sequences), so a cassette recorded as PASS has passed the structural
layer; its rubric verdict waits for the next live/drift run. Replay is
free and unjudged: the cassette stores what the agent did, grading is a
separate act with its own cost. The report's token blocks mirror this
exactly - a record run pays agent tokens only (the cheapest live pass),
live and drift pay the same agent calls plus every rubric graded
(judge calls x `runs`), replay pays nothing, and `tokens.judge` is
nonzero only where the judge actually ran.

## Adding another agent

Copy `agents/weather/agent.json`, point `url` at the new service, write
scenarios with `"agent": "<name>"`. No framework code changes.

For a definition-driven agent (no deployed service), copy `agents/unitconv/`
instead: the registry folder is the whole agent - `system_prompt`, tool
schemas (`tools.json`), local tool implementations
(`environment/tools.py`), a knowledge file - and scenarios reference it
with `"agent": "unitconv"` plus `"live": {"provider": "mistral"}`. The
runner itself drives the model and executes the local tools;
`scenarios/unitconv/*.json` show the pattern, including an injected tool
failure (`on_tool_error`) for chaos testing. To compose several agents,
see the Subagents section above and the `agents/orchestrator/` example.

## Docker (optional)

The runner needs only a Python interpreter, and the image reflects
that: it contains just the engine, the `agent_e2e` package plus
`run.py` and the license. Everything test-related (`config.json`,
`scenarios/`, `agents/`, `providers/`, `templates/`) stays in your
project folder and is mounted at run time:

    docker build --build-arg VERSION=1.0.0 -t ai-agent-e2e:1.0.0 .

Pass the same version in the tag and the label, and keep it equal to
the package version (`python3 -c "import agent_e2e; print(agent_e2e.__version__)"`)
and the git tag: one version per release, visible in `docker inspect`
as `org.opencontainers.image.version`. A plain `docker build -t ai-agent-e2e .`
still works; the label just reports `unversioned`.

    docker run --rm -v "$(pwd):/workspace" \
        ai-agent-e2e --suite weather --mode stub

Live, record and drift need the Mistral key:

    docker run --rm -v "$(pwd):/workspace" \
        -e MISTRAL_API_KEY=your_key \
        ai-agent-e2e --suite weather --record

Notes:

- One mount covers everything: the runner resolves config, scenarios,
  agents, providers and templates from the working directory, so
  cassettes, reports and anything it writes land in your project
  folder on the host. Nothing disappears with the container.
- The mounted project must contain `providers/` (used by live,
  record, drift and the judge) and `templates/` (used by the
  `--init-*` commands); both ship with the project.
- `127.0.0.1` inside the container is the container itself. To reach
  an agent deployed on the host, point the agent descriptor's `url`
  at `http://host.docker.internal:8001/agent` (on Linux also pass
  `--add-host=host.docker.internal:host-gateway`), or put the runner
  and the agent on the same Docker network and use the service name.
- On Windows PowerShell, use `${PWD}` instead of `$(pwd)`.

## Limitations (honest)

- The agent service must be reachable while live tests run; replay needs
  no service at all.
- The service under test sees one request per turn; conversation memory
  across turns is only testable if your service keeps sessions and the
  scenario uses multiple turns against the same session.
- The judge model has the same provider as the configured provider plugin;
  prefer a different (larger) model for judging to reduce self-grading bias.

## License

MIT. See the `LICENSE` file.
