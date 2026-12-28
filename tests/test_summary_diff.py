from pathlib import Path
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest

from agent_tracecheck import check_stream, compare_reports

ROOT = Path(__file__).resolve().parents[1]
VALID = ROOT / "examples" / "valid.ndjson"
INTERRUPTED = ROOT / "examples" / "interrupted.ndjson"


def rows():
    return [json.loads(line) for line in VALID.read_text(encoding="utf-8").splitlines()]


def report(events):
    data = "\n".join(json.dumps(row) for row in events).encode("utf-8")
    value = check_stream(io.BytesIO(data))
    return value


class SummaryDiffTests(unittest.TestCase):
    def compare(self, left, right):
        result = compare_reports(report(left), report(right), stable_ids=True)
        self.assertTrue(result["comparable"])
        return result

    def test_unchanged_summary_ignores_run_local_event_ids(self):
        left = rows()
        right = copy.deepcopy(left)
        right[0]["data"]["run_id"] = "different-run"
        for row in right:
            row["id"] = "new-" + row["id"]
            row["parents"] = ["new-" + p for p in row["parents"]]
            for key in ("call_id",):
                if key in row["data"]:
                    row["data"][key] = "new-" + row["data"][key]
            if "sources" in row["data"]:
                row["data"]["sources"] = ["new-" + p for p in row["data"]["sources"]]
        result = self.compare(left, right)
        self.assertTrue(result["same_summary"])
        self.assertEqual(result["scope"], "summary_only")

    def test_distinct_causal_arc_is_not_claimed_equivalent(self):
        left, right = rows(), rows()
        right[3]["parents"].append("e3")
        self.assertNotEqual(left, right)
        self.assertTrue(self.compare(left, right)["same_summary"])

    def test_valid_recorded_failure_and_digest_change(self):
        left, right = rows(), rows()
        right[6]["data"]["sha256"] = "b" * 64
        right[11]["data"]["status"] = "failed"
        right[12]["data"]["status"] = "failed"
        result = self.compare(left, right)
        self.assertFalse(result["same_summary"])
        changes = result["changes"]
        self.assertEqual(changes["run"]["run_status"]["after"], "failed")
        self.assertEqual(changes["tasks"]["changed"], [
            {"id": "verify", "fields": {"status": {"before": "succeeded", "after": "failed"}}}
        ])
        self.assertEqual(changes["artifacts"]["changed"][0]["fields"]["sha256"]["after"], "b" * 64)

    def test_added_removed_ids_are_explicit(self):
        left, right = rows(), rows()
        for row in right:
            if row["task"] == "verify":
                row["task"] = "inspect"
            if row["type"] == "artifact.publish":
                row["data"]["artifact_id"] = "revised-evidence"
        result = self.compare(left, right)
        self.assertEqual(result["changes"]["tasks"]["added"][0]["id"], "inspect")
        self.assertEqual(result["changes"]["tasks"]["removed"][0]["id"], "verify")
        self.assertEqual(result["changes"]["artifacts"]["added"][0]["id"], "revised-evidence")
        self.assertEqual(result["changes"]["artifacts"]["removed"][0]["id"], "evidence")

    def test_tool_and_event_counts(self):
        left, right = rows(), rows()
        right[5]["data"]["status"] = "error"
        result = self.compare(left, right)
        self.assertEqual(result["changes"]["run"]["tool_errors"], {"before": 0, "after": 1})

    def test_invalid_inputs_are_not_comparable(self):
        left, right = rows(), rows()[:-1]
        result = compare_reports(report(left), report(right), stable_ids=True)
        self.assertFalse(result["comparable"])
        self.assertIsNone(result["same_summary"])
        self.assertIsNone(result["changes"])
        self.assertIn("run.missing_finish", result["after"]["diagnostic_codes"])
        with self.assertRaises(ValueError):
            compare_reports(report(left), report(left), stable_ids=False)

    def cli(self, *args, input=None):
        return subprocess.run([sys.executable, "-m", "agent_tracecheck", *map(str, args)],
                              input=input, capture_output=True, cwd=ROOT, timeout=10)

    def test_cli_exit_contract(self):
        same = self.cli("diff", VALID, VALID, "--stable-ids")
        self.assertEqual(same.returncode, 0)
        self.assertTrue(json.loads(same.stdout)["same_summary"])
        invalid = self.cli("diff", VALID, INTERRUPTED, "--stable-ids")
        self.assertEqual(invalid.returncode, 3)
        self.assertFalse(json.loads(invalid.stdout)["comparable"])
        self.assertEqual(self.cli("diff", VALID, VALID).returncode, 2)
        self.assertEqual(self.cli("diff", "-", "-", "--stable-ids").returncode, 2)
        self.assertEqual(self.cli("diff", VALID, ROOT / "missing", "--stable-ids").returncode, 2)
        self.assertEqual(self.cli("diff", "-", VALID, "--stable-ids", input=VALID.read_bytes()).returncode, 0)
        with tempfile.TemporaryDirectory() as temp:
            changed = Path(temp) / "changed.ndjson"
            events = rows()
            events[6]["data"]["sha256"] = "a" * 64
            changed.write_text("\n".join(json.dumps(r) for r in events), encoding="utf-8")
            run = self.cli("diff", VALID, changed, "--stable-ids")
            self.assertEqual(run.returncode, 1)
            self.assertFalse(json.loads(run.stdout)["same_summary"])
