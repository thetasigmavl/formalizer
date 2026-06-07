"""Reference JSON-lines Lean checker worker.

This worker exists for protocol and parity experiments. It checks each request
by delegating to the existing subprocess backend, so it still pays per-request
`lake env lean` and is not expected to reduce Mathlib latency. A real P2C
latency improvement requires a native warm Lean worker/server proven against
the pinned Lean/Mathlib version.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping

from app.lean.checker import SubprocessLeanCheckerBackend


def main() -> int:
    for line in sys.stdin:
        response = _handle_line(line)
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


def _handle_line(line: str) -> Mapping[str, Any]:
    try:
        request = json.loads(line)
        if not isinstance(request, Mapping):
            raise ValueError("request must be a JSON object")
        request_id = request.get("id")
        if request.get("method") == "ping":
            return {"id": request_id, "ready": True}
        project_dir = request.get("project_dir")
        timeout_seconds = request.get("timeout_seconds")
        lean_code = request.get("lean_code")
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("request id must be a non-empty string")
        if not isinstance(project_dir, str) or not project_dir:
            raise ValueError("project_dir must be a non-empty string")
        if not isinstance(timeout_seconds, (int, float)):
            raise ValueError("timeout_seconds must be numeric")
        if not isinstance(lean_code, str):
            raise ValueError("lean_code must be a string")

        backend = SubprocessLeanCheckerBackend(
            project_dir=Path(project_dir),
            timeout_seconds=float(timeout_seconds),
        )
        result = backend.check(lean_code).to_dict()
        result["id"] = request_id
        return result
    except Exception as exc:
        request_id = None
        try:
            decoded = json.loads(line)
            if isinstance(decoded, Mapping) and isinstance(decoded.get("id"), str):
                request_id = decoded.get("id")
        except Exception:
            pass
        return {
            "id": request_id,
            "status": "OTHER_ERROR",
            "passed": False,
            "stdout": "",
            "stderr": str(exc),
            "returncode": None,
            "candidate_path": None,
            "message": "Reference subprocess JSON worker failed",
        }


if __name__ == "__main__":
    raise SystemExit(main())
