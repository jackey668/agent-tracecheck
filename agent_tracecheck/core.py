"""Version 1 append-only trace validation. Never executes a recorded action."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import BinaryIO, Callable

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
MAX_LINE = 256 * 1024
MAX_EVENTS = 100_000
MAX_PARENTS = 64
TERMINAL = {"succeeded", "failed", "cancelled"}


@dataclass(frozen=True)
class Diagnostic:
    line: int
    code: str
    message: str
    event_id: str | None = None


@dataclass
class Task:
    id: str
    dependencies: list[str]
    status: str
    last_event: str
    open_calls: set[str] = field(default_factory=set)
    calls: int = 0
    artifacts: list[str] = field(default_factory=list)


@dataclass
class Report:
    events: int = 0
    run_id: str | None = None
    run_status: str = "missing"
    tasks: list[dict] = field(default_factory=list)
    tools: dict = field(default_factory=lambda: {"calls": 0, "results": 0, "errors": 0})
    artifacts: list[dict] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.diagnostics

    def to_dict(self) -> dict:
        return {"schema_version": 1, "valid": self.valid, **asdict(self)}


class Violation(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise Violation(code, message)


def is_id(value) -> bool:
    return isinstance(value, str) and ID.fullmatch(value) is not None


def fields(data: dict, required: set[str]) -> None:
    require(type(data) is dict and set(data) == required, "schema.fields", "data must contain exactly the fields required by its event type")


def id_list(value) -> bool:
    return (type(value) is list and len(value) <= MAX_PARENTS and all(is_id(x) for x in value)
            and len(set(value)) == len(value))


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "json.duplicate_key", "JSON object contains a duplicate key")
        result[key] = value
    return result


def reject_constant(_value):
    raise Violation("json.constant", "non-finite JSON numbers are not allowed")


def parse_line(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, Violation):
            raise
        raise Violation("json.invalid", "expected one valid UTF-8 JSON object per line") from None


class Checker:
    def __init__(self):
        self.report = Report()
        self.seen = set()
        self.accepted: dict[str, str] = {}
        self.tasks: dict[str, Task] = {}
        self.run_start = None
        self.artifact_ids = set()

    def event(self, row, line):
        event_id = row.get("id") if type(row) is dict else None
        # Never echo invalid IDs or arbitrary payloads into diagnostics.
        visible_id = event_id if is_id(event_id) else None
        try:
            require(type(row) is dict and set(row) == {"id", "type", "parents", "task", "data"},
                    "schema.event", "expected exact event fields id, type, parents, task, data")
            require(is_id(event_id), "schema.id", "invalid event ID")
            require(event_id not in self.seen, "event.duplicate", "event ID already appeared")
            self.seen.add(event_id)
            self.apply(row)
            self.accepted[event_id] = row["type"]
            self.report.events += 1
        except Violation as exc:
            self.report.diagnostics.append(Diagnostic(line, exc.code, str(exc), visible_id))

    def apply(self, row):
        eid, kind, parents, tid, data = (row[k] for k in ("id", "type", "parents", "task", "data"))
        require(isinstance(kind, str) and type(data) is dict, "schema.type", "invalid type or data")
        require(id_list(parents), "schema.parents", "parents must be unique IDs, at most 64")
        require(all(p in self.accepted for p in parents), "causal.parent", "parent must refer to an accepted earlier event")
        require(tid is None or is_id(tid), "schema.task", "invalid task ID")
        require(self.report.run_status not in TERMINAL, "run.closed", "no events are allowed after run.finish")
        if kind == "run.start":
            fields(data, {"version", "run_id"})
            require(type(data["version"]) is int and data["version"] == 1 and is_id(data["run_id"]),
                    "run.version", "expected version 1 and a valid run_id")
            require(self.run_start is None and not parents and tid is None, "run.start", "run.start must be the first accepted event with no parents or task")
            self.run_start = eid
            self.report.run_id = data["run_id"]
            self.report.run_status = "running"
            return
        require(self.run_start is not None, "run.missing_start", "expected run.start first")
        require(bool(parents), "causal.parent", "non-start events require at least one parent")
        if kind == "run.finish":
            fields(data, {"status"})
            status = data["status"]
            require(tid is None and isinstance(status, str) and status in TERMINAL, "run.finish", "invalid run.finish status or task")
            require(self.tasks and all(t.status in TERMINAL for t in self.tasks.values()), "run.incomplete", "all tasks must be terminal before run.finish")
            require(all(t.last_event in parents for t in self.tasks.values()), "run.causal", "run.finish must directly cite every task terminal event")
            statuses = {t.status for t in self.tasks.values()}
            expected = "failed" if "failed" in statuses else "cancelled" if "cancelled" in statuses else "succeeded"
            require(status == expected, "run.status", "run status contradicts task outcomes")
            self.report.run_status = status
            return
        require(is_id(tid), "schema.task", "task event requires a task ID")
        if kind == "task.create":
            fields(data, {"depends_on"})
            deps = data["depends_on"]
            require(tid not in self.tasks, "task.duplicate", "task already exists")
            require(id_list(deps) and tid not in deps and all(d in self.tasks for d in deps), "task.dependencies", "dependencies must be unique earlier task IDs")
            require(len(self.tasks) < MAX_PARENTS, "run.task_limit", "trace supports at most 64 tasks")
            require(self.run_start in parents or bool(deps), "task.causal", "root task must cite run.start")
            require(all(self.tasks[d].last_event in parents for d in deps), "task.causal", "dependent task must cite each dependency's current event")
            self.tasks[tid] = Task(tid, list(deps), "pending", eid)
            return
        require(tid in self.tasks, "task.unknown", "task has not been created")
        task = self.tasks[tid]
        require(task.status not in TERMINAL, "task.closed", "no events are allowed after task terminal state")
        require(task.last_event in parents, "task.causal", "event must directly cite the preceding accepted task event")
        if kind == "task.start":
            fields(data, set())
            require(task.status == "pending", "task.transition", "only a pending task can start")
            require(all(self.tasks[d].status == "succeeded" for d in task.dependencies), "task.blocked", "all dependencies must have succeeded before starting")
            require(all(self.tasks[d].last_event in parents for d in task.dependencies), "task.causal", "start must cite dependency terminal events")
            task.status = "running"
        elif kind == "task.finish":
            fields(data, {"status"})
            status = data["status"]
            require(isinstance(status, str) and status in TERMINAL, "task.transition", "invalid task terminal status")
            require(task.status == "running" or (task.status == "pending" and status == "cancelled"), "task.transition", "only running tasks may finish, or pending tasks may cancel")
            require(not task.open_calls, "tool.unpaired", "cannot close task with unresolved tool calls")
            task.status = status
        elif kind == "tool.call":
            fields(data, {"tool"})
            require(task.status == "running" and is_id(data["tool"]), "tool.call", "tool call requires running task and valid tool name")
            task.open_calls.add(eid)
            task.calls += 1
            self.report.tools["calls"] += 1
        elif kind == "tool.result":
            fields(data, {"call_id", "status"})
            callid, status = data["call_id"], data["status"]
            require(task.status == "running" and is_id(callid) and callid in task.open_calls,
                    "tool.result", "result must refer to an unresolved call in the same running task")
            require(callid in parents, "tool.causal", "result must directly cite its call")
            require(isinstance(status, str) and status in {"ok", "error"}, "tool.status", "tool status must be ok or error")
            task.open_calls.remove(callid)
            self.report.tools["results"] += 1
            self.report.tools["errors"] += status == "error"
        elif kind == "artifact.publish":
            fields(data, {"artifact_id", "sha256", "sources"})
            aid, digest, sources = data["artifact_id"], data["sha256"], data["sources"]
            require(task.status == "running", "artifact.state", "artifact requires running task")
            require(is_id(aid) and aid not in self.artifact_ids and isinstance(digest, str) and SHA.fullmatch(digest) is not None,
                    "artifact.identity", "artifact requires unique ID and lowercase SHA-256")
            require(id_list(sources) and bool(sources) and all(s in parents for s in sources), "artifact.provenance", "artifact sources must be nonempty unique IDs cited as parents")
            self.artifact_ids.add(aid)
            task.artifacts.append(aid)
            self.report.artifacts.append({"id": aid, "task": tid, "event": eid, "sha256": digest, "sources": sources})
        else:
            raise Violation("schema.kind", "unknown event type")
        task.last_event = eid

    def finish(self, line: int) -> Report:
        if self.run_start is None:
            self.report.diagnostics.append(Diagnostic(line, "run.missing_start", "no accepted run.start"))
        if self.report.run_status not in TERMINAL:
            self.report.diagnostics.append(Diagnostic(line, "run.missing_finish", "trace has no accepted terminal run.finish"))
        for task in self.tasks.values():
            if task.status not in TERMINAL:
                self.report.diagnostics.append(Diagnostic(line, "task.incomplete", f"task {task.id} is {task.status}", task.last_event))
            if task.open_calls:
                self.report.diagnostics.append(Diagnostic(line, "tool.unpaired", f"task {task.id} has {len(task.open_calls)} unresolved tool call(s)", task.last_event))
            self.report.tasks.append({"id": task.id, "status": task.status, "dependencies": task.dependencies,
                                      "last_event": task.last_event, "tool_calls": task.calls,
                                      "unresolved_calls": sorted(task.open_calls), "artifacts": task.artifacts})
        return self.report


def check_stream(stream: BinaryIO, *, on_accepted: Callable[[dict], None] | None = None) -> Report:
    """Validate binary NDJSON; optional observer receives only accepted records.

    The observer must not mutate the records and is not a tool dispatcher.
    """
    checker = Checker()
    line = 0
    while True:
        raw = stream.readline(MAX_LINE + 1)
        if not raw:
            break
        line += 1
        if line > MAX_EVENTS:
            checker.report.diagnostics.append(Diagnostic(line, "input.event_limit", "trace exceeds 100000 lines"))
            break
        if len(raw) > MAX_LINE:
            # Consume the rest of this physical line in bounded chunks.
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(MAX_LINE + 1)
            checker.report.diagnostics.append(Diagnostic(line, "input.line_limit", "trace line exceeds 256 KiB"))
            continue
        try:
            row = parse_line(raw)
        except Violation as exc:
            checker.report.diagnostics.append(Diagnostic(line, exc.code, str(exc)))
            continue
        before = checker.report.events
        checker.event(row, line)
        if on_accepted is not None and checker.report.events > before:
            on_accepted(row)
    return checker.finish(line + 1)


def check_path(path: str | Path) -> Report:
    with Path(path).open("rb") as stream:
        return check_stream(stream)
