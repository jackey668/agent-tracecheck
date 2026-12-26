import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from agent_tracecheck import check_path, check_stream
from agent_tracecheck.core import MAX_LINE

ROOT = Path(__file__).resolve().parents[1]
VALID = ROOT / "examples" / "valid.ndjson"


def load():
    return [json.loads(line) for line in VALID.read_text(encoding="utf-8").splitlines()]


def report(rows):
    return check_stream(io.BytesIO(("\n".join(json.dumps(row) for row in rows) + "\n").encode()))


def codes(r):
    return {x.code for x in r.diagnostics}


class ContractTests(unittest.TestCase):
    def test_valid_replay(self):
        r = check_path(VALID)
        self.assertTrue(r.valid, r.diagnostics)
        self.assertEqual((r.events, r.run_status), (13, "succeeded"))
        self.assertEqual([x["status"] for x in r.tasks], ["succeeded", "succeeded"])
        self.assertEqual(r.tasks[1]["dependencies"], ["collect"])
        self.assertEqual(r.tools, {"calls": 2, "results": 2, "errors": 0})
        self.assertEqual(r.artifacts[0]["sources"], ["e6"])
        self.assertEqual(r.to_dict(), check_path(VALID).to_dict())

    def test_interrupted(self):
        r = check_path(ROOT / "examples/interrupted.ndjson")
        self.assertFalse(r.valid)
        self.assertEqual(r.events, 5)
        self.assertEqual(r.tasks[0]["unresolved_calls"], ["e5"])
        self.assertTrue({"run.missing_finish", "task.incomplete", "tool.unpaired"} <= codes(r))

    def test_forward_parent(self):
        rows = load()
        rows[5]["parents"] = ["e7"]
        self.assertIn("causal.parent", codes(report(rows)))

    def test_duplicate_event_id(self):
        rows = load()
        rows.insert(5, copy.deepcopy(rows[4]))
        r = report(rows)
        self.assertIn("event.duplicate", codes(r))
        self.assertEqual(r.events, 13)
        self.assertEqual(r.tools["calls"], 2)

    def test_failed_event_id_cannot_be_reused(self):
        rows = load()
        bad = copy.deepcopy(rows[4]); bad["parents"] = ["future"]
        rows.insert(4, bad)
        self.assertIn("event.duplicate", codes(report(rows)))

    def test_dependencies_must_exist(self):
        rows = load(); rows[2]["data"]["depends_on"] = ["not-created"]
        self.assertIn("task.dependencies", codes(report(rows)))

    def test_start_before_dependency_finish(self):
        rows = load()[:5]
        rows.append({"id":"early", "type":"task.start", "parents":["e3","e5"], "task":"verify", "data":{}})
        r = report(rows)
        self.assertIn("task.blocked", codes(r))
        self.assertEqual(r.tasks[1]["status"], "pending")

    def test_dependency_terminal_cite_required(self):
        rows = load(); rows[8]["parents"] = ["e3"]
        self.assertIn("task.causal", codes(report(rows)))

    def test_task_event_cites_latest(self):
        rows = load(); rows[4]["parents"] = ["e2"]
        self.assertIn("task.causal", codes(report(rows)))

    def test_cross_task_call_rejected(self):
        rows = load(); rows[10]["data"]["call_id"] = "e5"
        rows[10]["parents"].append("e5")
        self.assertIn("tool.result", codes(report(rows)))

    def test_parallel_calls_can_resolve_out_of_order(self):
        rows = load()[:5]
        rows.extend([
            {"id":"other-call", "type":"tool.call", "parents":["e5"], "task":"collect", "data":{"tool":"parallel.read"}},
            {"id":"other-result", "type":"tool.result", "parents":["other-call"], "task":"collect", "data":{"call_id":"other-call","status":"ok"}},
            {"id":"first-result", "type":"tool.result", "parents":["other-result","e5"], "task":"collect", "data":{"call_id":"e5","status":"ok"}},
            {"id":"collect-done", "type":"task.finish", "parents":["first-result"], "task":"collect", "data":{"status":"succeeded"}},
            {"id":"no-review", "type":"task.finish", "parents":["e3"], "task":"verify", "data":{"status":"cancelled"}},
            {"id":"run-end", "type":"run.finish", "parents":["collect-done","no-review"], "task":None, "data":{"status":"cancelled"}},
        ])
        r = report(rows)
        self.assertTrue(r.valid, r.diagnostics)
        self.assertEqual(r.tools, {"calls":2,"results":2,"errors":0})

    def test_duplicate_result_rejected(self):
        rows = load()[:6]
        rows.append({"id":"twice", "type":"tool.result", "parents":["e6","e5"], "task":"collect", "data":{"call_id":"e5","status":"ok"}})
        r = report(rows)
        self.assertIn("tool.result", codes(r)); self.assertEqual(r.tools["results"],1)

    def test_pending_finish(self):
        rows = load()[:2]
        rows.append({"id":"bad", "type":"task.finish", "parents":["e2"], "task":"collect","data":{"status":"succeeded"}})
        self.assertIn("task.transition", codes(report(rows)))

    def test_unresolved_calls_block_finish(self):
        rows = load()[:5]
        rows.append({"id":"bad", "type":"task.finish", "parents":["e5"], "task":"collect","data":{"status":"failed"}})
        self.assertIn("tool.unpaired", codes(report(rows)))

    def test_artifact_provenance(self):
        rows = load(); rows[6]["data"]["sources"] = ["e5"]
        r = report(rows); self.assertIn("artifact.provenance", codes(r)); self.assertEqual(r.artifacts,[])

    def test_duplicate_artifact_and_malformed_digest(self):
        rows = load()[:7]
        duplicate = copy.deepcopy(rows[-1]); duplicate["id"] = "dup"; duplicate["parents"] = ["e7","e6"]
        rows.append(duplicate)
        self.assertIn("artifact.identity", codes(report(rows)))
        rows = load(); rows[6]["data"]["sha256"] = "not-a-digest"
        self.assertIn("artifact.identity", codes(report(rows)))

    def test_run_finish_requires_task_terminals(self):
        rows = load(); rows[-1]["parents"] = ["e12"]
        self.assertIn("run.causal", codes(report(rows)))

    def test_run_finish_failure_must_match(self):
        rows = load(); rows[-2]["data"]["status"] = "failed"
        self.assertIn("run.status", codes(report(rows)))
        rows[-1]["data"]["status"] = "failed"
        r = report(rows); self.assertTrue(r.valid, r.diagnostics); self.assertEqual(r.run_status, "failed")

    def test_cancelled_pending_task_valid(self):
        rows = load()[:2]
        rows.extend([{"id":"cancel", "type":"task.finish", "parents":["e2"], "task":"collect","data":{"status":"cancelled"}},
                    {"id":"end", "type":"run.finish", "parents":["cancel"], "task":None,"data":{"status":"cancelled"}}])
        self.assertTrue(report(rows).valid)

    def test_post_terminal_event_rejected(self):
        rows = load()
        rows.append({"id":"late", "type":"task.create", "parents":["e1"], "task":"later","data":{"depends_on":[]}})
        self.assertIn("run.closed", codes(report(rows)))

    def test_tool_error_is_not_trace_failure(self):
        rows = load(); rows[5]["data"]["status"] = "error"
        r = report(rows); self.assertTrue(r.valid); self.assertEqual(r.tools["errors"],1)

    def test_invalid_types_do_not_crash(self):
        tests = [(0,"type",[]), (0,"parents",[{}]), (0,"task",{}), (0,"data",[])]
        for idx,key,value in tests:
            with self.subTest(key=key):
                rows = load(); rows[idx][key] = value
                self.assertFalse(report(rows).valid)
        rows = load(); rows[5]["data"]["status"] = []
        self.assertIn("tool.status",codes(report(rows)))

    def test_bad_utf8_duplicate_key_and_nonfinite(self):
        raw = b'\xff\n{"id":"x","id":"y"}\n{"a":NaN}\n'
        self.assertTrue({"json.invalid","json.duplicate_key","json.constant"} <= codes(check_stream(io.BytesIO(raw))))

    def test_bounded_line_recovers_next_event(self):
        raw = b"a"*(MAX_LINE+1) + b"\n" + VALID.read_bytes()
        r = check_stream(io.BytesIO(raw))
        self.assertEqual(r.events,13)
        self.assertIn("input.line_limit",codes(r))

    def test_event_cap(self):
        with patch("agent_tracecheck.core.MAX_EVENTS", 3):
            r = check_path(VALID)
        self.assertIn("input.event_limit", codes(r)); self.assertEqual(r.events,3)

    def test_extra_data_fields_rejected_without_echo(self):
        rows = load(); rows[4]["data"]["private_payload"] = "do-not-echo-this"
        r = report(rows)
        self.assertIn("schema.fields", codes(r)); self.assertNotIn("do-not-echo-this", json.dumps(r.to_dict()))


class CLITests(unittest.TestCase):
    def cli(self, *args, input=None):
        return subprocess.run([sys.executable,"-m","agent_tracecheck",*args], cwd=ROOT,
                              capture_output=True,input=input,timeout=10)

    def test_check_replay_stdin_and_json(self):
        result = self.cli("check", str(VALID))
        self.assertEqual(result.returncode,0); self.assertIn(b"PASS",result.stdout)
        replay = self.cli("replay", str(VALID))
        self.assertIn(b"verify: succeeded",replay.stdout)
        result = self.cli("check","-","--json",input=VALID.read_bytes())
        self.assertEqual(result.returncode,0); self.assertEqual(json.loads(result.stdout),check_path(VALID).to_dict())

    def test_invalid_and_missing_file_exit_codes(self):
        fail = self.cli("check", str(ROOT / "examples/interrupted.ndjson"),"--json")
        self.assertEqual(fail.returncode,1)
        self.assertFalse(json.loads(fail.stdout)["valid"])
        fail = self.cli("check", str(ROOT / "not-a-real-file"))
        self.assertEqual(fail.returncode,2); self.assertIn(b"could not read input",fail.stderr)


if __name__ == "__main__":
    unittest.main()
