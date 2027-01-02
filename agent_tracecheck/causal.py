"""Compare validated declared event graphs under explicit stable event IDs."""
from __future__ import annotations

from copy import deepcopy
from typing import BinaryIO

from .compare import _records
from .core import check_stream


def _capture(stream: BinaryIO):
    events = {}

    def accepted(row):
        data = deepcopy(row["data"])
        # Run identity is local; all other declared fields are compared.
        if row["type"] == "run.start":
            data.pop("run_id")
        for key in ("depends_on", "sources"):
            if key in data:
                data[key] = sorted(data[key])
        events[row["id"]] = {
            "type": row["type"], "task": row["task"],
            "parents": sorted(row["parents"]), "data": data,
        }

    report = check_stream(stream, on_accepted=accepted)
    return report, events


def compare_graphs(before: BinaryIO, after: BinaryIO, *, stable_event_ids: bool) -> dict:
    """Only compare complete valid traces; caller declares stable event/task/artifact IDs.

    Compare direct arcs, task association and declared event data. Ignore
    physical ordering of independent events, run IDs and order of set-like
    fields. This is not graph isomorphism, execution or authenticity proof.
    """
    if stable_event_ids is not True:
        raise ValueError("comparison requires caller-declared stable event, task and artifact IDs")
    left, a = _capture(before)
    right, b = _capture(after)
    result = {
        "schema": "agent-tracecheck/causal-diff/v1",
        "alignment": "caller_declared_stable_event_task_artifact_ids",
        "scope": "declared_direct_event_graph",
        "before": {"run_id": left.run_id, "valid": left.valid,
                   "diagnostic_codes": sorted({d.code for d in left.diagnostics})},
        "after": {"run_id": right.run_id, "valid": right.valid,
                  "diagnostic_codes": sorted({d.code for d in right.diagnostics})},
        "comparable": left.valid and right.valid,
        "same_graph": None,
        "changes": None,
    }
    if result["comparable"]:
        changes = _records(a, b)
        result["changes"] = changes
        result["same_graph"] = not any(changes.values())
    return result
