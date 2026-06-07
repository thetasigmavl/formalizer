#!/usr/bin/env bash
set -euo pipefail

# Operator-approved P2C.8 direct Lean checker benchmark.
# This runs controlled theorem-statement snippets through the checker inside
# the API container. It does not call /formalize, LLM providers, Loogle, review
# endpoints, or trusted-data write paths.
# Pass --list-cases or set AI4MATH_P2C5_LIST_CASES=1 to list available cases
# without running Lean.
# Default case group is light. Set AI4MATH_P2C_CASE_GROUP=representative,
# heavy, or all to change group selection. heavy/all should be explicit.
# Set AI4MATH_P2C5_CASES="init_true,nat_arithmetic" or
# AI4MATH_P2C5_CASES="init_true nat_arithmetic" to select exact cases.

env_file="${AI4MATH_ENV_FILE:-.env.production}"
compose_file="${AI4MATH_COMPOSE_FILE:-docker-compose.example.yml}"
api_service="${AI4MATH_API_SERVICE:-ai4math-api}"
data_dir="${AI4MATH_DATA_DIR:-/opt/ai4math/data}"
lean_project_host_dir="${AI4MATH_LEAN_PROJECT_HOST_DIR:-/opt/ai4math/lean-project}"
timeout_seconds="${AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS:-${AI4MATH_LEAN_TIMEOUT_SECONDS:-600}}"
repeats="${AI4MATH_P2C5_REPEATS:-1}"
case_group="${AI4MATH_P2C_CASE_GROUP:-${AI4MATH_P2C5_CASE_GROUP:-light}}"
output_path="${AI4MATH_P2C5_OUTPUT_PATH:-/data/p2c8-lean-import-strategy-$(date -u +%Y%m%dT%H%M%SZ).json}"
repo_root="$(pwd)"
list_cases="${AI4MATH_P2C5_LIST_CASES:-}"

if [[ "${1:-}" == "--list-cases" ]]; then
  list_cases=1
  shift
fi

if [[ "$#" -gt 0 ]]; then
  echo "p2c8-benchmark: unexpected argument(s): $*" >&2
  echo "p2c8-benchmark: supported argument: --list-cases" >&2
  exit 2
fi

if [[ ! -f "$env_file" ]]; then
  echo "p2c8-benchmark: missing env file: $env_file" >&2
  exit 2
fi

if [[ ! -f "$compose_file" ]]; then
  echo "p2c8-benchmark: missing Compose file: $compose_file" >&2
  exit 2
fi

if [[ ! -d "$repo_root/app" ]]; then
  echo "p2c8-benchmark: run from the repository root; missing $repo_root/app" >&2
  exit 2
fi

if [[ ! "$timeout_seconds" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "p2c8-benchmark: AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS must be positive" >&2
  exit 2
fi

if [[ "$timeout_seconds" == "0" || "$timeout_seconds" == "0.0" || "$timeout_seconds" == "0.00" ]]; then
  echo "p2c8-benchmark: AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS must be positive" >&2
  exit 2
fi

if [[ ! "$repeats" =~ ^[0-9]+$ ]] || [[ "$repeats" -lt 1 ]]; then
  echo "p2c8-benchmark: AI4MATH_P2C5_REPEATS must be a positive integer" >&2
  exit 2
fi

case "$case_group" in
  light|representative|heavy|all)
    ;;
  *)
    echo "p2c8-benchmark: AI4MATH_P2C_CASE_GROUP must be light, representative, heavy, or all" >&2
    exit 2
    ;;
esac

if [[ "$case_group" == "heavy" || "$case_group" == "all" ]]; then
  echo "p2c8-benchmark: WARNING case_group=$case_group can run slow Mathlib/fallback checks." >&2
  echo "p2c8-benchmark: heavy/all must be an explicit operator choice." >&2
fi

strategy_args=()
if [[ -n "${AI4MATH_P2C5_STRATEGIES:-}" ]]; then
  for strategy in ${AI4MATH_P2C5_STRATEGIES}; do
    strategy_args+=(--strategy "$strategy")
  done
fi

case_args=()
if [[ -n "${AI4MATH_P2C5_CASES:-}" ]]; then
  normalized_cases="${AI4MATH_P2C5_CASES//,/ }"
  for case_id in $normalized_cases; do
    case_args+=(--case "$case_id")
  done
fi

echo "p2c8-benchmark: direct Lean checker only"
echo "p2c8-benchmark: not a live /formalize latency benchmark"
echo "p2c8-benchmark: does not call provider, Loogle, /formalize, review endpoints, or trusted writes"
echo "p2c8-benchmark: env_file=$env_file compose_file=$compose_file service=$api_service"
echo "p2c8-benchmark: lean_project_host_dir=$lean_project_host_dir timeout_seconds=$timeout_seconds repeats=$repeats"
echo "p2c8-benchmark: case_group=$case_group"
echo "p2c8-benchmark: output_path=$output_path"
if [[ -n "${AI4MATH_P2C5_CASES:-}" ]]; then
  echo "p2c8-benchmark: selected_cases=${AI4MATH_P2C5_CASES}"
else
  echo "p2c8-benchmark: selected_cases=case_group:$case_group"
fi

benchmark_args=(
  python -m app.lean.direct_benchmark
)

if [[ -n "$list_cases" && "$list_cases" != "0" && "$list_cases" != "false" ]]; then
  benchmark_args+=(--list-cases)
else
  benchmark_args+=(
    --project-dir /lean-project
    --timeout "$timeout_seconds"
    --backend subprocess
    --repeats "$repeats"
    --output "$output_path"
    --case-group "$case_group"
    "${strategy_args[@]}"
    "${case_args[@]}"
  )
fi

AI4MATH_ENV_FILE="$env_file" \
AI4MATH_DATA_DIR="$data_dir" \
AI4MATH_LEAN_PROJECT_HOST_DIR="$lean_project_host_dir" \
docker compose --env-file "$env_file" -f "$compose_file" run --rm \
  -v "$repo_root/app:/app/app:ro" \
  "$api_service" \
  "${benchmark_args[@]}"

echo "p2c8-benchmark: complete"
