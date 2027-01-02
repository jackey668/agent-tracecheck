"""Command-line checker and deterministic replay summary."""
import argparse
from contextlib import ExitStack
import json
import sys

from .core import check_path, check_stream
from .compare import compare_reports
from .causal import compare_graphs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "replay", "diff", "causal-diff"))
    parser.add_argument("trace", help="NDJSON file; - reads stdin")
    parser.add_argument("other", nargs="?", help="second NDJSON trace for comparison")
    parser.add_argument("--stable-ids", action="store_true", help="declare stable logical IDs for diff")
    parser.add_argument("--stable-event-ids", action="store_true", help="declare stable event, task and artifact IDs for causal-diff")
    parser.add_argument("--json", action="store_true", help="emit machine-readable report")
    args = parser.parse_args(argv)
    if args.command == "causal-diff":
        if args.other is None or not args.stable_event_ids or args.stable_ids:
            parser.error("causal-diff requires two traces and --stable-event-ids")
        if args.trace == args.other == "-":
            parser.error("causal-diff cannot read both inputs from stdin")
        try:
            with ExitStack() as stack:
                def stream(path):
                    return sys.stdin.buffer if path == "-" else stack.enter_context(open(path, "rb"))
                result = compare_graphs(stream(args.trace), stream(args.other), stable_event_ids=True)
        except OSError:
            print("tracecheck: could not read input", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2, ensure_ascii=True))
        if not result["comparable"]:
            return 3
        return 0 if result["same_graph"] else 1
    if args.command == "diff":
        if args.other is None or not args.stable_ids or args.stable_event_ids:
            parser.error("diff requires two traces and --stable-ids")
        if args.trace == args.other == "-":
            parser.error("diff cannot read both inputs from stdin")
        try:
            before = check_stream(sys.stdin.buffer) if args.trace == "-" else check_path(args.trace)
            after = check_stream(sys.stdin.buffer) if args.other == "-" else check_path(args.other)
        except OSError:
            print("tracecheck: could not read input", file=sys.stderr)
            return 2
        result = compare_reports(before, after, stable_ids=True)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        if not result["comparable"]:
            return 3
        return 0 if result["same_summary"] else 1
    if args.other is not None or args.stable_ids or args.stable_event_ids:
        parser.error("comparison arguments are for diff or causal-diff only")
    try:
        report = check_stream(sys.stdin.buffer) if args.trace == "-" else check_path(args.trace)
    except OSError:
        print("tracecheck: could not read input", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=True))
    else:
        print(f"{'PASS' if report.valid else 'FAIL'} | {report.events} accepted events | run {report.run_status}")
        for d in report.diagnostics:
            where = f" ({d.event_id})" if d.event_id else ""
            print(f"line {d.line} [{d.code}]{where}: {d.message}")
        if args.command == "replay":
            print("Tasks (accepted events only):")
            for task in report.tasks:
                print(f"  {task['id']}: {task['status']} | depends on {', '.join(task['dependencies']) or '-'} | {task['tool_calls']} call(s)")
            print(f"Tools: {report.tools['calls']} calls, {report.tools['results']} results, {report.tools['errors']} errors")
            print("Declared artifacts:")
            for artifact in report.artifacts:
                print(f"  {artifact['id']} | sha256={artifact['sha256']} | sources={','.join(artifact['sources'])}")
    return 0 if report.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
