"""Compare declared logical IDs in valid trace summaries, not event graphs."""
from __future__ import annotations

from .core import Report


def _records(before: dict, after: dict) -> dict:
    return {
        "added": [{"id": key, **after[key]} for key in sorted(after.keys() - before.keys())],
        "removed": [{"id": key, **before[key]} for key in sorted(before.keys() - after.keys())],
        "changed": [
            {"id": key, "fields": {
                field: {"before": before[key][field], "after": after[key][field]}
                for field in sorted(before[key]) if before[key][field] != after[key][field]
            }}
            for key in sorted(before.keys() & after.keys()) if before[key] != after[key]
        ],
    }


def compare_reports(before: Report, after: Report, *, stable_ids: bool) -> dict:
    """Compare checked reports; caller must explicitly declare stable logical IDs.

    Neither equal summaries nor different summaries establish event-level causal
    equivalence, semantic correctness, authorship, or execution.
    """
    if stable_ids is not True:
        raise ValueError("comparison requires caller-declared stable task and artifact IDs")
    result = {
        "schema": "agent-tracecheck/summary-diff/v1",
        "alignment": "caller_declared_stable_logical_ids",
        "scope": "summary_only",
        "before": {"run_id": before.run_id, "valid": before.valid,
                   "diagnostic_codes": sorted({d.code for d in before.diagnostics})},
        "after": {"run_id": after.run_id, "valid": after.valid,
                  "diagnostic_codes": sorted({d.code for d in after.diagnostics})},
        "comparable": before.valid and after.valid,
        "same_summary": None,
        "changes": None,
    }
    if not result["comparable"]:
        return result

    def task_records(report):
        return {item["id"]: {
            "status": item["status"], "dependencies": sorted(item["dependencies"]),
            "tool_calls": item["tool_calls"],
        } for item in report.tasks}

    def artifact_records(report):
        return {item["id"]: {"task": item["task"], "sha256": item["sha256"]}
                for item in report.artifacts}

    def fields(report):
        return {"accepted_events": report.events, "run_status": report.run_status,
                **{f"tool_{key}": value for key, value in report.tools.items()}}

    left, right = fields(before), fields(after)
    run = {key: {"before": left[key], "after": right[key]}
           for key in sorted(left) if left[key] != right[key]}
    tasks = _records(task_records(before), task_records(after))
    artifacts = _records(artifact_records(before), artifact_records(after))
    result["changes"] = {"run": run, "tasks": tasks, "artifacts": artifacts}
    result["same_summary"] = not (run or any(tasks.values()) or any(artifacts.values()))
    return result
