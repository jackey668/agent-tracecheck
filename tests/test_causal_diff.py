from copy import deepcopy
import io
import json
import subprocess
import sys
import unittest

from agent_tracecheck import compare_graphs, compare_reports
from tests.test_summary_diff import ROOT, VALID, INTERRUPTED, rows, report


def binary(events):
    return io.BytesIO(("\n".join(json.dumps(e) for e in events) + "\n").encode())


class CausalDiffTests(unittest.TestCase):
    def compare(self, a, b):
        return compare_graphs(binary(a), binary(b), stable_event_ids=True)

    def test_summary_collision_detected(self):
        a, b = rows(), rows()
        b[3]["parents"].append("e3")
        self.assertTrue(compare_reports(report(a), report(b), stable_ids=True)["same_summary"])
        result = self.compare(a, b)
        self.assertTrue(result["comparable"])
        self.assertFalse(result["same_graph"])
        self.assertEqual(result["changes"]["changed"], [
            {"id": "e4", "fields": {"parents": {"before": ["e2"], "after": ["e2", "e3"]}}}
        ])

    def test_independent_order_and_set_order(self):
        a = rows()
        # Make verify an independent root and remove its dependency's terminal link.
        a[2]["parents"] = ["e1"]
        a[2]["data"]["depends_on"] = []
        a[8]["parents"] = ["e3"]
        b = deepcopy(a)
        # Two root creates share only run.start; either order is valid.
        b[1], b[2] = b[2], b[1]
        b[-1]["parents"].reverse()
        b[0]["data"]["run_id"] = "second-run"
        result = self.compare(a, b)
        self.assertTrue(result["comparable"])
        self.assertTrue(result["same_graph"])

    def test_declared_tool_and_artifact_evidence_differs(self):
        a, b = rows(), rows()
        b[4]["data"]["tool"] = "synthetic.other"
        b[6]["parents"].append("e5")
        b[6]["data"]["sources"] = ["e5"]
        result = self.compare(a, b)
        self.assertEqual([e["id"] for e in result["changes"]["changed"]], ["e5", "e7"])
        self.assertEqual(result["changes"]["changed"][0]["fields"]["data"]["after"]["tool"],
                         "synthetic.other")

    def test_changed_ids_are_not_inferred(self):
        a, b = rows(), rows()
        b[4]["id"] = "new-call"
        b[5]["parents"] = ["new-call"]
        b[5]["data"]["call_id"] = "new-call"
        result = self.compare(a, b)
        self.assertTrue(result["comparable"])
        self.assertEqual([e["id"] for e in result["changes"]["added"]], ["new-call"])
        self.assertEqual([e["id"] for e in result["changes"]["removed"]], ["e5"])

    def test_invalid_and_absent_alignment(self):
        a, b = rows(), rows()[:-1]
        result = self.compare(a, b)
        self.assertFalse(result["comparable"])
        self.assertIsNone(result["same_graph"])
        self.assertIsNone(result["changes"])
        self.assertIn("run.missing_finish", result["after"]["diagnostic_codes"])
        with self.assertRaises(ValueError):
            compare_graphs(binary(a), binary(a), stable_event_ids=False)

    def test_cli(self):
        def cli(*args, input=None):
            return subprocess.run([sys.executable, "-m", "agent_tracecheck", *map(str, args)],
                                  input=input, capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(cli("causal-diff", VALID, VALID).returncode, 2)
        self.assertEqual(cli("causal-diff", "-", "-", "--stable-event-ids").returncode, 2)
        same = cli("causal-diff", "-", VALID, "--stable-event-ids", input=VALID.read_bytes())
        self.assertEqual(same.returncode, 0)
        self.assertTrue(json.loads(same.stdout)["same_graph"])
        b = rows()
        b[3]["parents"].append("e3")
        change = cli("causal-diff", VALID, "-", "--stable-event-ids", input=binary(b).read())
        self.assertEqual(change.returncode, 1)
        self.assertFalse(json.loads(change.stdout)["same_graph"])
        self.assertEqual(cli("causal-diff", VALID, INTERRUPTED, "--stable-event-ids").returncode, 3)
        self.assertEqual(cli("diff", VALID, VALID, "--stable-ids", "--stable-event-ids").returncode, 2)
