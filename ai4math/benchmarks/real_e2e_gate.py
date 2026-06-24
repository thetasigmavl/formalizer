"""Real end-to-end gate for live-provider + Lean + HTTP + queue + SQLite."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx

from app.core.config import AppSettings, ConfigurationError, load_settings
from app.db.repositories import SqlAlchemyFormalizationRepository
from app.db.session import create_database_engine, create_session_factory, init_db
from app.core.observability import redact


JsonDict = dict[str, Any]
DEFAULT_TIMEOUT_SECONDS = 1200.0
DEFAULT_POLL_SECONDS = 0.5
ENV_FILE_CANDIDATES = (Path(".env.local"), Path(".env.production"))
PROCESS_OUTPUT_MAX_CHARS = 4000


@dataclass(frozen=True)
class GateCase:
    id: str
    domain: str
    language: str
    problem: str
    expected_statuses: tuple[str, ...]
    expected_verdicts: tuple[str, ...]
    expect_lean_pass: bool
    expect_no_stale_error: bool = True
    max_candidates: int = 2


def _default_cases() -> list[GateCase]:
    return [
        GateCase(
            id="nt_sum_first_n_odd_numbers_en",
            domain="number_theory",
            language="en",
            problem="The sum of the first n odd numbers is n squared.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="nt_sum_first_n_odd_numbers_zh",
            domain="number_theory",
            language="zh",
            problem="前 n 个奇数之和等于 n 的平方。",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="topology_compact_image_continuous",
            domain="topology",
            language="en",
            problem="The continuous image of a compact set is compact.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="topology_compact_image_continuous_zh",
            domain="topology",
            language="zh",
            problem="紧空间到豪斯多夫空间的连续映射，其像是紧集。",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="graph_cycle_vertex_two_neighbors",
            domain="graph_theory",
            language="en",
            problem="If a simple graph contains a cycle, then some vertex on that cycle has two distinct neighbors.",
            expected_statuses=("HUMAN_REVIEW", "REJECTED"),
            expected_verdicts=("HUMAN_REVIEW", "REJECTED", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="real_bolzano_weierstrass_sequence",
            domain="real_analysis",
            language="en",
            problem="Every bounded sequence of real numbers has a convergent subsequence.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="measure_monotone_convergence_nonnegative",
            domain="measure_theory",
            language="en",
            problem="For a monotone increasing sequence of nonnegative measurable functions, the integral of the pointwise supremum is the supremum of the integrals.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="linear_rank_nullity_finite_dimensional",
            domain="linear_algebra",
            language="en",
            problem="For a linear map between finite-dimensional vector spaces, the rank plus the nullity equals the dimension of the domain.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="algebra_lagrange_finite_group",
            domain="abstract_algebra",
            language="en",
            problem="The order of a subgroup of a finite group divides the order of the group.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="order_knaster_tarski_complete_lattice",
            domain="order_lattice",
            language="en",
            problem="Every monotone function on a complete lattice has a fixed point, and the set of fixed points forms a complete lattice.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="prob_polya_random_walk_recurrence",
            domain="probability",
            language="en",
            problem="Polya's recurrence theorem says that the simple symmetric random walk on the integer lattice Z^d is recurrent in dimensions one and two and transient in dimensions three and higher.",
            expected_statuses=("HUMAN_REVIEW",),
            expected_verdicts=("HUMAN_REVIEW", "HIGH_CONFIDENCE"),
            expect_lean_pass=True,
        ),
        GateCase(
            id="negative_true_placeholder",
            domain="number_theory",
            language="en",
            problem="Prove True.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=False,
            expect_no_stale_error=False,
        ),
        GateCase(
            id="negative_fake_predicate",
            domain="graph_theory",
            language="en",
            problem="Every graph contains a cycle.",
            expected_statuses=("REJECTED",),
            expected_verdicts=("REJECTED",),
            expect_lean_pass=False,
            expect_no_stale_error=False,
        ),
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-provider", action="store_true", help="Use configured live provider.")
    parser.add_argument("--real-lean", action="store_true", help="Use configured real Lean checker.")
    parser.add_argument("--fresh-db", required=True, help="Path to a fresh SQLite database file.")
    parser.add_argument("--output", required=True, help="Path to write the JSON report.")
    parser.add_argument("--server-host", default="127.0.0.1")
    parser.add_argument("--server-port", type=int, default=8123)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--cases", nargs="*", help="Optional subset of case ids to run.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_local_env_files()
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    if not args.real_provider or settings.llm_provider != "openai":
        print("blocked: live provider not enabled", file=sys.stderr)
        return 3
    if not args.real_lean or not settings.lean_project_dir:
        print("blocked: real Lean project not enabled", file=sys.stderr)
        return 3
    if not settings.openai_api_key:
        print("blocked: missing OPENAI_API_KEY", file=sys.stderr)
        return 3

    db_path = Path(args.fresh_db)
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    database_url = f"sqlite:///{db_path}"

    try:
        report = asyncio.run(
            _run_gate(
                settings=settings,
                db_path=db_path,
                database_url=database_url,
                cases=_selected_cases(args.cases),
                host=args.server_host,
                port=args.server_port,
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
            )
        )
    except Exception as exc:
        report = _failure_report(
            settings=settings,
            db_path=db_path,
            server_host=args.server_host,
            server_port=args.server_port,
            error=exc,
        )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(_summary(report), indent=2, ensure_ascii=False, sort_keys=True))
    return 0 if report.get("passed") else 1


def _selected_cases(case_ids: Sequence[str] | None) -> list[GateCase]:
    cases = _default_cases()
    if not case_ids:
        return cases
    wanted = {case_id for case_id in case_ids}
    return [case for case in cases if case.id in wanted]


async def _run_gate(
    *,
    settings: AppSettings,
    db_path: Path,
    database_url: str,
    cases: Sequence[GateCase],
    host: str,
    port: int,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    engine = create_database_engine(database_url)
    init_db(engine)
    repository = SqlAlchemyFormalizationRepository(create_session_factory(engine))
    process, selected_port = _start_uvicorn_process(
        host=host,
        preferred_port=port,
        settings=settings,
        database_url=database_url,
    )
    base_url = f"http://{host}:{selected_port}"
    report: JsonDict = {
        "passed": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": _run_text(["git", "rev-parse", "HEAD"]).strip(),
        "git_status": _run_text(["git", "status", "--short"]).splitlines(),
        "db_path": str(db_path),
        "server_url": base_url,
        "provider_type": settings.llm_provider,
        "model_name": settings.openai_model,
        "lean_version": _lean_version(Path(settings.lean_project_dir) if settings.lean_project_dir else None),
        "mathlib_revision": _mathlib_revision(),
        "settings": _redacted_settings(settings),
        "module_paths": _module_paths(),
        "module_hashes": _module_hashes(),
        "cases": [],
    }
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout_seconds) as client:
            await _wait_for_health(
                client,
                process=process,
                timeout_seconds=timeout_seconds,
                poll_seconds=poll_seconds,
            )
            for case in cases:
                try:
                    result = await _run_case(
                        client,
                        repository,
                        case,
                        timeout_seconds=timeout_seconds,
                        poll_seconds=poll_seconds,
                    )
                except Exception as exc:
                    result = {
                        "id": case.id,
                        "domain": case.domain,
                        "task_id": None,
                        "candidate_id": None,
                        "pass": False,
                        "fatal_error": _stringify_exception(exc),
                    }
                report["cases"].append(result)
        report["passed"] = _all_cases_passed(report["cases"])
        return report
    finally:
        await _stop_uvicorn_process(process)


async def _run_case(
    client: httpx.AsyncClient,
    repository: SqlAlchemyFormalizationRepository,
    case: GateCase,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    started = time.monotonic()
    response = await client.post(
        "/formalize",
        json={
            "problem": case.problem,
            "language_hint": case.language,
            "domain_hint": case.domain,
            "max_candidates": case.max_candidates,
        },
        headers=_api_headers(),
    )
    response.raise_for_status()
    task_id = response.json()["task_id"]
    task = await _wait_for_terminal_task(
        client,
        task_id,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
    )
    best_candidate_id = _best_candidate_id(task)
    detail = None
    if best_candidate_id:
        detail_response = await client.get(f"/candidates/{best_candidate_id}", headers=_api_headers())
        detail_response.raise_for_status()
        detail = detail_response.json()
    db_task = repository.get_task(task_id)
    db_candidate = repository.get_candidate(best_candidate_id) if best_candidate_id else None
    candidate_detail = detail or {}
    result = {
        "id": case.id,
        "domain": case.domain,
        "task_id": task_id,
        "candidate_id": best_candidate_id,
        "lean_status": _lean_status(task),
        "hard_gates": bool(_mapping_get(task, "lean_check_result", "passed", default=False)),
        "roundtrip": _roundtrip_verdict(task),
        "critic": _critic_verdict(task),
        "score": task.get("validation_score"),
        "validation_verdict": task.get("validation_verdict"),
        "task_status": task.get("status"),
        "repair_count": _repair_count(task),
        "import_attempts": _import_attempt_count(task),
        "full_mathlib_used": _full_mathlib_used(task),
        "stage_timings": dict(task.get("timings") or {}),
        "api_task": task,
        "candidate_detail": candidate_detail,
        "db_task": db_task,
        "db_candidate": db_candidate,
        "consistency": _consistency_report(task, candidate_detail, db_task, db_candidate),
        "actual_vs_expected": {
            "status_ok": task.get("status") in case.expected_statuses,
            "verdict_ok": task.get("validation_verdict") in case.expected_verdicts,
            "lean_ok": bool(_mapping_get(task, "lean_check_result", "passed", default=False)) == case.expect_lean_pass,
            "stale_error_cleared": (
                (not case.expect_no_stale_error)
                or _no_stale_error(task.get("errors") or [])
            ),
        },
        "elapsed_seconds": time.monotonic() - started,
    }
    result["pass"] = all(result["actual_vs_expected"].values()) and result["consistency"]["ok"]
    return result


async def _wait_for_terminal_task(
    client: httpx.AsyncClient,
    task_id: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> JsonDict:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = await client.get(f"/formalize/{task_id}", headers=_api_headers())
        payload = response.json()
        if payload["status"] in {"HUMAN_REVIEW", "HUMAN_ACCEPTED", "REJECTED"}:
            return payload
        await asyncio.sleep(poll_seconds)
    raise TimeoutError(f"task {task_id} did not finish")


async def _wait_for_health(
    client: httpx.AsyncClient,
    *,
    process: subprocess.Popen[str],
    timeout_seconds: float,
    poll_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        returncode = process.poll()
        if returncode is not None:
            stdout, stderr = await asyncio.to_thread(process.communicate, timeout=1)
            raise RuntimeError(
                "uvicorn exited before health check "
                f"returncode={returncode} stdout={_truncate_output(stdout)!r} "
                f"stderr={_truncate_output(stderr)!r}"
            )
        try:
            response = await client.get("/health")
        except httpx.HTTPError:
            response = None
        if response is not None and response.status_code == 200:
            return
        await asyncio.sleep(poll_seconds)
    raise TimeoutError("health check timed out")


def _start_uvicorn_process(
    *,
    host: str,
    preferred_port: int,
    settings: AppSettings,
    database_url: str,
) -> tuple[subprocess.Popen[str], int]:
    selected_port = _select_port(host, preferred_port)
    env = os.environ.copy()
    env["AI4MATH_DATABASE_URL"] = database_url
    env["AI4MATH_REQUIRE_API_KEY"] = "false"
    env["AI4MATH_RATE_LIMIT_ENABLED"] = "false"
    env["AI4MATH_ASYNC_FORMALIZE_ENABLED"] = "true"
    env["AI4MATH_FORMALIZE_MAX_CONCURRENT"] = "1"
    env["AI4MATH_FORMALIZE_QUEUE_MAX_SIZE"] = "4"
    env["AI4MATH_FORMALIZE_QUEUE_POLL_SECONDS"] = str(DEFAULT_POLL_SECONDS)
    env["AI4MATH_LLM_PROVIDER"] = "openai"
    if settings.lean_project_dir:
        env["AI4MATH_LEAN_PROJECT_DIR"] = settings.lean_project_dir
    if settings.openai_base_url:
        env["AI4MATH_OPENAI_BASE_URL"] = settings.openai_base_url
    if settings.openai_model:
        env["AI4MATH_OPENAI_MODEL"] = settings.openai_model
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        str(selected_port),
        "--log-level",
        "warning",
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    return process, selected_port


async def _stop_uvicorn_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 10)
        except subprocess.TimeoutExpired:
            process.kill()


def _select_port(host: str, preferred_port: int) -> int:
    if preferred_port > 0 and _port_available(host, preferred_port):
        return preferred_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _api_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    api_key = os.environ.get("AI4MATH_API_KEYS", "").split(",")[0].strip()
    if api_key:
        headers["X-AI4Math-API-Key"] = api_key
    return headers


def _run_text(command: Sequence[str]) -> str:
    return subprocess.run(command, check=False, capture_output=True, text=True).stdout


def _module_paths() -> JsonDict:
    import app.validation.scoring as scoring
    import app.validation.service as service
    import app.core.pipeline as pipeline
    import app.db.repositories as repositories
    import app.lean.checker as checker

    return {
        "app.validation.scoring": str(Path(scoring.__file__).resolve()),
        "app.validation.service": str(Path(service.__file__).resolve()),
        "app.core.pipeline": str(Path(pipeline.__file__).resolve()),
        "app.db.repositories": str(Path(repositories.__file__).resolve()),
        "app.lean.checker": str(Path(checker.__file__).resolve()),
    }


def _module_hashes() -> JsonDict:
    return {name: _sha256(Path(path)) for name, path in _module_paths().items()}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _redacted_settings(settings: AppSettings) -> JsonDict:
    data = asdict(settings)
    return redact(data)


def _failure_report(
    *,
    settings: AppSettings,
    db_path: Path,
    server_host: str,
    server_port: int,
    error: BaseException,
) -> JsonDict:
    return {
        "passed": False,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": _run_text(["git", "rev-parse", "HEAD"]).strip(),
        "git_status": _run_text(["git", "status", "--short"]).splitlines(),
        "db_path": str(db_path),
        "server_url": f"http://{server_host}:{server_port}",
        "provider_type": settings.llm_provider,
        "model_name": settings.openai_model,
        "lean_version": _lean_version(Path(settings.lean_project_dir) if settings.lean_project_dir else None),
        "mathlib_revision": _mathlib_revision(),
        "settings": _redacted_settings(settings),
        "module_paths": _module_paths(),
        "module_hashes": _module_hashes(),
        "cases": [],
        "fatal_error": _stringify_exception(error),
    }


def _lean_version(project_dir: Path | None) -> str | None:
    if project_dir is None:
        return None
    try:
        completed = subprocess.run(
            ["lake", "env", "lean", "--version"],
            cwd=project_dir,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    text = (completed.stdout or completed.stderr or "").strip()
    return text or None


def _mathlib_revision() -> str | None:
    manifest_path = Path("app/lean/project/lake-manifest.json")
    if not manifest_path.exists():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    for package in data.get("packages") or []:
        if isinstance(package, Mapping) and package.get("name") == "mathlib":
            rev = package.get("rev")
            return str(rev) if rev is not None else None
    return None


def load_local_env_files() -> None:
    for path in ENV_FILE_CANDIDATES:
        if not path.exists():
            continue
        for key, value in _parse_env_file(path).items():
            os.environ.setdefault(key, value)


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        values[key] = value.strip().strip('"').strip("'")
    return values


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mapping_get(value: Any, *keys: str, default: Any = None) -> Any:
    current: Any = value
    for key in keys:
        if not isinstance(current, Mapping):
            return default
        current = current.get(key)
    return default if current is None else current


def _best_candidate_id(task: Mapping[str, Any]) -> str | None:
    best_candidate = task.get("best_candidate")
    if isinstance(best_candidate, Mapping):
        candidate_id = best_candidate.get("candidate_id")
        if candidate_id is not None:
            return str(candidate_id)
    candidate_id = task.get("best_candidate_id")
    return str(candidate_id) if candidate_id is not None else None


def _critic_verdict(task: Mapping[str, Any]) -> str | None:
    report = task.get("validation_report")
    if not isinstance(report, Mapping):
        return None
    critic = report.get("critic")
    if not isinstance(critic, Mapping):
        return None
    verdict = critic.get("effective_verdict") or critic.get("verdict")
    return str(verdict) if verdict is not None else None


def _stringify_exception(exc: BaseException) -> str:
    text = f"{exc.__class__.__name__}: {exc}"
    return redact(text)


def _truncate_output(text: str | None) -> str:
    value = text or ""
    if len(value) <= PROCESS_OUTPUT_MAX_CHARS:
        return value
    return value[-PROCESS_OUTPUT_MAX_CHARS:]


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _consistency_report(
    task: Mapping[str, Any],
    candidate_detail: Mapping[str, Any],
    db_task: Mapping[str, Any] | None,
    db_candidate: Mapping[str, Any] | None,
) -> JsonDict:
    task_best_candidate = _mapping_or_empty(task.get("best_candidate"))
    checks = {
        "task_vs_detail_candidate_id": task_best_candidate.get("candidate_id") == candidate_detail.get("candidate_id"),
        "task_vs_db_candidate_id": task_best_candidate.get("candidate_id") == (db_candidate or {}).get("candidate_id"),
        "task_vs_db_status": task.get("status") == (db_task or {}).get("status"),
        "task_vs_db_best_candidate_id": task.get("best_candidate_id") == (db_task or {}).get("best_candidate_id"),
        "task_vs_detail_validation_verdict": task.get("validation_verdict") == candidate_detail.get("validation_verdict"),
        "task_vs_db_validation_verdict": task.get("validation_verdict") == (db_task or {}).get("validation_verdict"),
        "task_vs_detail_validation_score": _floatish(task.get("validation_score")) == _floatish(candidate_detail.get("validation_score")),
        "task_vs_db_validation_score": _floatish(task.get("validation_score")) == _floatish((db_task or {}).get("validation_score")),
        "task_vs_db_errors": task.get("errors") == (db_task or {}).get("errors"),
    }
    return {"ok": all(checks.values()), "checks": checks}


def _floatish(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _lean_status(task: Mapping[str, Any]) -> str | None:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        value = lean.get("classification") or lean.get("status")
        if value is not None:
            return str(value)
    return None


def _roundtrip_verdict(task: Mapping[str, Any]) -> str | None:
    report = task.get("validation_report")
    if isinstance(report, Mapping):
        roundtrip = report.get("roundtrip")
        if isinstance(roundtrip, Mapping):
            verdict = roundtrip.get("verdict")
            return str(verdict) if verdict is not None else None
    return None


def _repair_count(task: Mapping[str, Any]) -> int:
    timings = task.get("timings")
    if isinstance(timings, Mapping):
        repair = timings.get("repair")
        if isinstance(repair, Mapping):
            rounds = repair.get("round_count")
            if isinstance(rounds, int):
                return rounds
    return 0


def _import_attempt_count(task: Mapping[str, Any]) -> int:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        attempts = lean.get("import_attempts")
        if isinstance(attempts, Sequence):
            return len(list(attempts))
    return 0


def _full_mathlib_used(task: Mapping[str, Any]) -> bool:
    lean = task.get("lean_check_result")
    if isinstance(lean, Mapping):
        return bool(lean.get("full_mathlib_used"))
    return False


def _no_stale_error(errors: Sequence[Mapping[str, Any]]) -> bool:
    return not any(
        "No generated Lean candidate passed" in str(error.get("message") or "")
        for error in errors
        if isinstance(error, Mapping)
    )


def _all_cases_passed(cases: Sequence[Mapping[str, Any]]) -> bool:
    return all(bool(case.get("pass")) for case in cases)


def _summary(report: Mapping[str, Any]) -> JsonDict:
    return {
        "passed": report.get("passed"),
        "case_count": len(report.get("cases") or []),
        "git_sha": report.get("git_sha"),
        "db_path": report.get("db_path"),
        "server_url": report.get("server_url"),
    }


if __name__ == "__main__":
    raise SystemExit(main())
