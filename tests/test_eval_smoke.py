import json
import subprocess
import sys
from pathlib import Path


def test_deterministic_ci_smoke_runner_passes(tmp_path):
    root = Path(__file__).resolve().parents[1]
    report_path = tmp_path / "smoke-report.json"
    completed = subprocess.run(
        [sys.executable, "scripts/eval_smoke.py", "--output", str(report_path)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["suite"] == "ci-deterministic-smoke"
    assert report["passed"] is True
    assert {case["id"] for case in report["cases"]} == {
        "SMOKE-RETRIEVAL-HIT",
        "SMOKE-RETRIEVAL-EMPTY",
        "SMOKE-TOOL-INPUT-BOUNDARY",
        "SMOKE-TOOL-WHITELIST",
        "SMOKE-AGENT-GROUNDED",
    }
    assert all(case["passed"] for case in report["cases"])
