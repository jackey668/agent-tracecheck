"""Command-line checker and deterministic replay summary."""
import argparse
import json
import sys

from .core import check_path, check_stream


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "replay"))
    parser.add_argument("trace", help="NDJSON file; - reads stdin")
    parser.add_argument("--json", action="store_true", help="emit machine-readable report")
    args = parser.parse_args(argv)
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
