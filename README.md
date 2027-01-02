# Agent Tracecheck

> **Get the source:** Clone this repository and run the Quickstart commands from its root. The [original v0.1 source archive](agent-tracecheck-source.zip) is also retained as a snapshot. The repository includes regression tests and a CI workflow for Linux and Windows (Python 3.10 and 3.12). See the Actions tab for recorded CI results.

**A local-first trace contract for dependable agent workflows.**

Agent Tracecheck reads an append-only NDJSON execution trace and checks causal references, per-task state transitions, tool call/result pairing, dependency ordering, declared artifact provenance, and terminal states. It reconstructs a deterministic task summary **without** running tools or calling any AI service.

This makes it useful as a lightweight CI gate when multiple agents produce a plan, execute tasks, use tools, and review evidence. It catches structural inconsistencies; it cannot judge the truth of the content or authenticate an actor.

## Quickstart

Python 3.10+, no runtime dependencies. From the checkout:

```sh
python -m agent_tracecheck check examples/valid.ndjson
python -m agent_tracecheck replay examples/valid.ndjson
python -m agent_tracecheck check examples/interrupted.ndjson --json
python -m unittest discover -s tests -v
```

The valid example prints `PASS | 13 accepted events | run succeeded`. The interrupted example returns exit 1 with incomplete-task, unresolved-call, and missing-terminal diagnostics. Output never runs a recorded tool. Optional installation: `python -m pip install .` (requires a setuptools >=77.0.3 build environment); then use `agent-tracecheck` instead of `python -m agent_tracecheck`.

`check` prints a concise verdict and violations. `replay` adds the accepted events' reconstructed task, tool and artifact state (not a rerun). `--json` gives the same complete report for both commands. Use `-` for stdin. Return codes: 0 structurally valid complete run (even if recorded outcome is failed/cancelled), 1 invalid/incomplete trace, 2 unreadable file or invalid CLI invocation.

## Compare two independent runs

```sh
python -m agent_tracecheck diff examples/valid.ndjson examples/valid.ndjson --stable-ids
python -m agent_tracecheck diff examples/valid.ndjson examples/interrupted.ndjson --stable-ids
```

Use `diff` only when you deliberately reuse the same **logical task and
artifact IDs** across traces. The option `--stable-ids` declares that alignment;
the checker cannot infer or verify it. Different run IDs and event IDs are
allowed. Output is deterministic JSON with schema
`agent-tracecheck/summary-diff/v1`: accepted event count, terminal run status,
tool totals, task additions/removals/status/dependencies/tool counts,
and declared artifact additions/removals/owner/digest differences. Each changed
field has before and after values. Both inputs must pass the existing structural
validator. An invalid or incomplete run yields diagnostic codes and
`comparable:false`, `same_summary:null`, `changes:null`; a structurally valid
recorded failed/cancelled run remains comparable.

**Summary equality is not event-graph equality.** The report deliberately
ignores event IDs, event order and causal arcs, artifact source-event IDs,
tool identities and per-call histories. It does not authenticate actors,
recompute artifact bytes, or judge work quality. Use a separate audit if you
need any of those guarantees (see the declared graph comparison below). Exit 0 means same compared summary, 1 changed
summary, 2 unreadable input or invalid invocation, 3 non-comparable traces.
Either input can be stdin (`-`), but not both. Existing check/replay behavior
and JSON schema are unchanged.

## Compare declared causal graphs

```sh
python -m agent_tracecheck causal-diff examples/valid.ndjson examples/valid.ndjson --stable-event-ids
```

When the producer deliberately preserves **event, task, and artifact IDs**, use
`causal-diff` to locate direct parent-arc changes, added/removed events, event
type/task changes, and differences in declared data (including tool identities,
call links and artifact sources). A valid trace with the same summary but an
extra cross-task parent is detected. The result uses the separate
`agent-tracecheck/causal-diff/v1` schema and `same_graph` verdict. It ignores
run IDs, physical ordering of independent events, and ordering in parent,
dependency and source ID sets. It compares direct arcs, not transitive closure,
and does not infer event identities or graph isomorphism. Both traces must
pass the existing validator; invalid inputs are non-comparable. Exit codes
0/1/2/3 are equal/different/input error/non-comparable. No external calls,
artifact-byte verification, authorization or semantic claims are made.
This explicit comparison retains the accepted event records from both
bounded traces in memory. The existing `diff` summary and check/replay output
contracts remain unchanged.

## Trace contract, v1

Every physical line is a UTF-8 JSON object with **exactly** `id`, `type`, `parents`, `task`, and `data`. IDs are ASCII letters, digits, dots, colons, underscores and hyphens, start with a letter or digit, and are no longer than 96 characters. Use `task:null` for run-level events. Parents are distinct IDs of already accepted earlier events. Each non-start event requires a parent. Duplicate IDs and JSON keys are rejected. Keep task IDs and event IDs separate. Example:

```json
{"id":"s1","type":"run.start","parents":[],"task":null,"data":{"version":1,"run_id":"demo"}}
{"id":"t1","type":"task.create","parents":["s1"],"task":"collect","data":{"depends_on":[]}}
```

Each subsequent task event **directly** cites the preceding accepted event from that task; additional parents can record cross-task evidence. The stream order defines the observed sequence, not wall-clock order. Each event type has exactly these data fields:

| Type | Data | Required state / behavior |
|---|---|---|
| `run.start` | `version:1, run_id` | First accepted event; no parents |
| `task.create` | `depends_on:[]` | Unique task; dependencies refer to earlier-created tasks, cite each dependency's current event. Root tasks cite run start. |
| `task.start` | `{}` | Pending; all dependencies succeeded and their terminal events are cited |
| `tool.call` | `tool` | Running; event ID is the call ID |
| `tool.result` | `call_id, status` | Running; exactly one result per same-task unresolved call, directly cite original call; status `ok` or `error` |
| `artifact.publish` | `artifact_id, sha256, sources` | Running; globally unique artifact ID, declared lowercase SHA-256, nonempty source event IDs all cited as parents |
| `task.finish` | `status` | Running -> `succeeded`, `failed`, `cancelled`; pending -> `cancelled` only. No unresolved calls. |
| `run.finish` | `status` | All tasks terminal and directly cited; failure dominates cancellation, otherwise success. At least one task. |

The checker accepts at most 64 tasks (ensures terminal references fit), 64 parents per event, 100,000 lines and 256 KiB per line. Invalid events are not applied, even if later lines reference them. Reports may contain cascading diagnostics; fix early errors first. Every accepted event remains in memory (bounded by the event limit); this is not a distributed trace collector. IDs are reserved on first structurally recognized event even if its transition fails. A run has no implicit terminal state at EOF.

### Why direct causal references?

A trace can have valid JSON and still be impossible: a reviewer starts before evidence exists; a tool result refers to another actor's call; an artifact references a future event; a successful run hides an unfinished task. The explicit previous-event and dependency-terminal links detect these mistakes. A tool error is a recorded outcome, not automatically a task failure, because a task may recover.

```mermaid
flowchart LR
  A[run.start] --> B[collect task]
  B --> C[tool call]
  C --> D[tool result]
  D --> E[artifact digest]
  E --> F[collect succeeds]
  F --> G[verify starts]
  G --> H[verify succeeds]
  F --> I[run.finish]
  H --> I
```

## Python library

```python
from agent_tracecheck import check_path

report = check_path("examples/valid.ndjson")
assert report.valid
assert report.run_status == "succeeded"
print(report.to_dict()["artifacts"])
```

You can also call `check_stream` with any binary file-like stream. No tool arguments, conversation text, credentials, or executable paths are needed. Outputs include allowed identifiers and declared digests, so choose synthetic/non-sensitive IDs and review output before sharing.

## Limitations & safety

- No replay of external side effects, no model calls, no background process, no network.
- A declared SHA-256 is checked for syntax and its reference links, **not** recomputed against a file. No artifact paths are accepted; upstream code must hash and verify authorized bytes itself.
- A well-formed trace is not proof of authorization, correctness, tool execution, or real research performance. A producer can lie. A log must be trustworthy to make its evidentiary claims meaningful.
- No generic OpenTelemetry, provider-specific trace import, scheduler, or persistent storage is implemented. v1 is a small explicit contract. Adapt providers to it without copying private prompt or response text.

## 中文简介

Agent Tracecheck 是不依赖模型 API 的本地 Agent 执行轨迹检查器：验证事件先后关系、任务依赖、工具调用与结果配对、产物摘要的来源引用和任务终止状态。它只能判断日志结构是否自洽，不重跑工具，也不证明日志内容真实、模型正确或权限合法。
新版 `diff --stable-ids` 支持对齐逻辑任务与制品 ID 后比较两个有效运行：任务状态、依赖、工具计数以及制品哈希；相同摘要不代表相同因果图。若生产者明确复用事件、任务和制品 ID，另用 `causal-diff --stable-event-ids` 比较直接因果边、事件字段与声明的证据引用；不自动推断身份，也不证明实际执行。

## Development

Original project built with AI-assisted development under `jackey668`; synthetic examples only. MIT licensed. No vendor integration or real conversation data included. Contributions should include reproducible tests and explain any contract changes.
