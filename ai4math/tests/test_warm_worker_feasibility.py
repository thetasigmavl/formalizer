from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from app.lean.parser import LeanCheckStatus
from app.lean.sanitizer import sanitize_lean_candidate
from app.lean.warm_worker_feasibility import (
    build_p2c3_feasibility_report,
    warm_worker_isolation_probe_cases,
)
from app.lean.worker_backend import JSONLinesLeanWorkerBackend


def write_minimal_lake_project(project_dir: str | Path) -> None:
    path = Path(project_dir)
    (path / "lakefile.toml").write_text('name = "test_project"\n', encoding="utf-8")
    (path / "lean-toolchain").write_text("leanprover/lean4:v4.29.1\n", encoding="utf-8")
    (path / "lake-manifest.json").write_text('{"version": "1.1.0"}\n', encoding="utf-8")


class WarmWorkerFeasibilityTests(unittest.TestCase):
    def test_feasibility_report_records_no_real_warm_latency_claim(self) -> None:
        report = build_p2c3_feasibility_report()

        self.assertEqual(report.production_default_backend, "subprocess")
        self.assertFalse(report.real_warm_worker_implemented)
        self.assertEqual(report.latency_claim, "none")
        self.assertIn("lake env lean", " ".join(report.blocked_reason))
        self.assertIn("AI4MATH_LEAN_CHECKER_BACKEND=subprocess", " ".join(report.required_proof_points))

    def test_isolation_probe_cases_are_sanitizer_compatible(self) -> None:
        cases = warm_worker_isolation_probe_cases()

        for name, code in cases.items():
            with self.subTest(name=name):
                sanitized = sanitize_lean_candidate(code)
                self.assertIn("import Mathlib", sanitized.code)
                self.assertIn("set_option autoImplicit false", sanitized.code)

    def test_mocked_worker_isolation_probe_does_not_leak_prior_name(self) -> None:
        cases = warm_worker_isolation_probe_cases()
        backend = self.probe_backend()
        try:
            first = backend.check(cases["prior_declaration"])
            second = backend.check(cases["uses_prior_declaration"])
        finally:
            backend.close()

        self.assertTrue(first.passed)
        self.assertEqual(first.status, LeanCheckStatus.PASS_WITH_SORRY)
        self.assertFalse(second.passed)
        self.assertEqual(second.status, LeanCheckStatus.UNKNOWN_IDENTIFIER)
        self.assertIn("p2c3_prior_name", second.stderr)

    def test_mocked_worker_isolation_probe_does_not_leak_prior_option(self) -> None:
        cases = warm_worker_isolation_probe_cases()
        backend = self.probe_backend()
        try:
            first = backend.check(cases["sets_option"])
            second = backend.check(cases["option_probe"])
        finally:
            backend.close()

        self.assertTrue(first.passed)
        self.assertTrue(second.passed)
        self.assertIn("option_state_visible=false", second.stdout)

    def test_experimental_probe_still_uses_backend_sanitizer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = write_probe_worker(tmp_dir)
            log_path = Path(tmp_dir) / "worker.log"
            backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script), str(log_path)),
            )
            try:
                result = backend.check("example : True := by\n  sorry\n")
            finally:
                backend.close()

        self.assertFalse(result.passed)
        self.assertTrue(result.rejected_by_sanitizer)
        self.assertEqual(result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertFalse(log_path.exists())

    def test_timeout_crash_and_protocol_probe_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "project"
            project_dir.mkdir()
            write_minimal_lake_project(project_dir)
            worker_script = write_probe_worker(tmp_dir)
            timeout_backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=0.05,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                timeout_result = timeout_backend.check(
                    "theorem p2c3_timeout_probe : True := by\n  sorry\n"
                )
                after_timeout = timeout_backend.check(
                    "theorem p2c3_after_timeout : True := by\n  sorry\n"
                )
            finally:
                timeout_backend.close()

            protocol_backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                protocol_result = protocol_backend.check(
                    "theorem p2c3_protocol_probe : True := by\n  sorry\n"
                )
            finally:
                protocol_backend.close()

            crash_backend = JSONLinesLeanWorkerBackend(
                project_dir=project_dir,
                timeout_seconds=1.0,
                worker_command=(sys.executable, str(worker_script)),
            )
            try:
                crash_result = crash_backend.check(
                    "theorem p2c3_crash_probe : True := by\n  sorry\n"
                )
            finally:
                crash_backend.close()

        self.assertFalse(timeout_result.passed)
        self.assertEqual(timeout_result.status, LeanCheckStatus.TIMEOUT)
        self.assertTrue(after_timeout.passed)
        self.assertFalse(protocol_result.passed)
        self.assertEqual(protocol_result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertFalse(crash_result.passed)
        self.assertEqual(crash_result.status, LeanCheckStatus.OTHER_ERROR)
        self.assertEqual(crash_result.returncode, 9)

    def probe_backend(self) -> JSONLinesLeanWorkerBackend:
        self._tmp_dir = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmp_dir.name)
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        write_minimal_lake_project(project_dir)
        worker_script = write_probe_worker(tmp_path)
        backend = JSONLinesLeanWorkerBackend(
            project_dir=project_dir,
            timeout_seconds=1.0,
            worker_command=(sys.executable, str(worker_script)),
        )
        self.addCleanup(self._tmp_dir.cleanup)
        return backend


def write_probe_worker(tmp_dir: str | Path) -> Path:
    script_path = Path(tmp_dir) / "p2c3_probe_worker.py"
    script_path.write_text(
        """\
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

log_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if log_path is not None:
    log_path.write_text(json.dumps({"started": True, "count": 0}), encoding="utf-8")

prior_name_seen = False
prior_option_seen = False

for line in sys.stdin:
    request = json.loads(line)
    if request.get("method") == "ping":
        print(json.dumps({"id": request["id"], "ready": True}), flush=True)
        continue
    if log_path is not None:
        state = json.loads(log_path.read_text(encoding="utf-8"))
        state["count"] = state.get("count", 0) + 1
        log_path.write_text(json.dumps(state), encoding="utf-8")

    code = request.get("lean_code", "")
    if "p2c3_timeout_probe" in code:
        time.sleep(2)
        continue
    if "p2c3_crash_probe" in code:
        sys.exit(9)
    if "p2c3_protocol_probe" in code:
        print("not-json", flush=True)
        continue
    if "p2c3_prior_name" in code and "p2c3_uses_prior_name" not in code:
        prior_name_seen = True
        print(json.dumps({
            "id": request["id"],
            "status": "PASS_WITH_SORRY",
            "passed": True,
            "stdout": "",
            "stderr": "warning: declaration uses 'sorry'",
            "returncode": 0,
        }), flush=True)
        continue
    if "p2c3_uses_prior_name" in code:
        _ = prior_name_seen
        print(json.dumps({
            "id": request["id"],
            "status": "UNKNOWN_IDENTIFIER",
            "passed": False,
            "stdout": "",
            "stderr": "unknown identifier 'p2c3_prior_name'",
            "returncode": 1,
        }), flush=True)
        continue
    if "set_option pp.all true" in code:
        prior_option_seen = True
        print(json.dumps({
            "id": request["id"],
            "status": "PASS_WITH_SORRY",
            "passed": True,
            "stdout": "",
            "stderr": "warning: declaration uses 'sorry'",
            "returncode": 0,
        }), flush=True)
        continue
    if "p2c3_option_probe" in code:
        _ = prior_option_seen
        print(json.dumps({
            "id": request["id"],
            "status": "PASS_WITH_SORRY",
            "passed": True,
            "stdout": "option_state_visible=false",
            "stderr": "warning: declaration uses 'sorry'",
            "returncode": 0,
        }), flush=True)
        continue

    print(json.dumps({
        "id": request["id"],
        "status": "PASS_WITH_SORRY",
        "passed": True,
        "stdout": "",
        "stderr": "warning: declaration uses 'sorry'",
        "returncode": 0,
    }), flush=True)
""",
        encoding="utf-8",
    )
    return script_path


if __name__ == "__main__":
    unittest.main()
