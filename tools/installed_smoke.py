"""Build the local wheel and exercise only its installed CLI in a fresh venv."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import tempfile
import venv
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline-build", action="store_true",
                        help="use an already provisioned build environment")
    args = parser.parse_args()
    build_options = ["--no-index", "--no-build-isolation"] if args.offline_build else []
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="tracecheck-wheel-") as tmp:
        work = Path(tmp)
        wheels = work / "wheels"
        wheels.mkdir()
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps",
                        "--wheel-dir", str(wheels), *build_options, str(ROOT)], check=True, env=env, cwd=work)
        wheel, = wheels.glob("agent_tracecheck-*.whl")
        with zipfile.ZipFile(wheel) as built:
            metadata, = [name for name in built.namelist() if name.endswith(".dist-info/METADATA")]
            assert b"License-Expression: MIT" in built.read(metadata)
            assert any(name.endswith(".dist-info/licenses/LICENSE") for name in built.namelist())
        virtual = work / "venv"
        venv.EnvBuilder(with_pip=True).create(virtual)
        bin_dir = virtual / ("Scripts" if os.name == "nt" else "bin")
        python = bin_dir / ("python.exe" if os.name == "nt" else "python")
        command = bin_dir / ("agent-tracecheck.exe" if os.name == "nt" else "agent-tracecheck")
        subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
                       check=True, env=env, cwd=work)

        def run(*args, code):
            p = subprocess.run([str(command), *map(str, args)], capture_output=True,
                               env=env, cwd=work, timeout=30)
            if p.returncode != code:
                raise RuntimeError((p.returncode, p.stdout, p.stderr))
            return json.loads(p.stdout)

        valid, interrupted = [ROOT / "examples" / name
                              for name in ("valid.ndjson", "interrupted.ndjson")]
        success = run("check", valid, "--json", code=0)
        assert success["valid"] and success["events"] == 13
        failure = run("check", interrupted, "--json", code=1)
        codes = {r["code"] for r in failure["diagnostics"]}
        assert {"run.missing_finish", "task.incomplete", "tool.unpaired"} <= codes
        assert run("diff", valid, valid, "--stable-ids", code=0)["same_summary"]
        assert not run("diff", valid, interrupted, "--stable-ids", code=3)["comparable"]
        assert run("causal-diff", valid, valid, "--stable-event-ids", code=0)["same_graph"]
        rows = [json.loads(line) for line in valid.read_text(encoding="utf-8").splitlines()]
        rows[3]["parents"].append("e3")
        changed = work / "changed.ndjson"
        changed.write_bytes(("\n".join(json.dumps(row) for row in rows) + "\n").encode("utf-8"))
        assert run("diff", valid, changed, "--stable-ids", code=0)["same_summary"]
        assert not run("causal-diff", valid, changed, "--stable-event-ids", code=1)["same_graph"]
        assert not run("causal-diff", valid, interrupted, "--stable-event-ids", code=3)["comparable"]
        print("PASS: installed wheel check/diff/causal-diff, MIT metadata and license")


if __name__ == "__main__":
    main()
