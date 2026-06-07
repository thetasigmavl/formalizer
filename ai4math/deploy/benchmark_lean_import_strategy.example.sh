#!/usr/bin/env bash
set -euo pipefail

# Operator-approved P2C.7 direct Lean checker benchmark.
# This runs controlled theorem-statement snippets through the checker inside
# the API container. It does not call /formalize, LLM providers, Loogle, review
# endpoints, or trusted-data write paths.
# Pass --list-cases or set AI4MATH_P2C5_LIST_CASES=1 to list available cases
# without running Lean.
# Set AI4MATH_P2C5_CASES="init_true finset_odd_sum" to select cases.

env_file="${AI4MATH_ENV_FILE:-.env.production}"
compose_file="${AI4MATH_COMPOSE_FILE:-docker-compose.example.yml}"
api_service="${AI4MATH_API_SERVICE:-ai4math-api}"
data_dir="${AI4MATH_DATA_DIR:-/opt/ai4math/data}"
lean_project_host_dir="${AI4MATH_LEAN_PROJECT_HOST_DIR:-/opt/ai4math/lean-project}"
timeout_seconds="${AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS:-${AI4MATH_LEAN_TIMEOUT_SECONDS:-600}}"
repeats="${AI4MATH_P2C5_REPEATS:-1}"
output_path="${AI4MATH_P2C5_OUTPUT_PATH:-/data/p2c7-lean-import-strategy-$(date -u +%Y%m%dT%H%M%SZ).json}"
repo_root="$(pwd)"
list_cases="${AI4MATH_P2C5_LIST_CASES:-}"

if [[ "${1:-}" == "--list-cases" ]]; then
  list_cases=1
  shift
fi

if [[ "$#" -gt 0 ]]; then
  echo "p2c7-benchmark: unexpected argument(s): $*" >&2
  echo "p2c7-benchmark: supported argument: --list-cases" >&2
  exit 2
fi

if [[ ! -f "$env_file" ]]; then
  echo "p2c7-benchmark: missing env file: $env_file" >&2
  exit 2
fi

if [[ ! -f "$compose_file" ]]; then
  echo "p2c7-benchmark: missing Compose file: $compose_file" >&2
  exit 2
fi

if [[ ! -d "$repo_root/app" ]]; then
  echo "p2c7-benchmark: run from the repository root; missing $repo_root/app" >&2
  exit 2
fi

if [[ ! "$timeout_seconds" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "p2c7-benchmark: AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS must be positive" >&2
  exit 2
fi

if [[ "$timeout_seconds" == "0" || "$timeout_seconds" == "0.0" || "$timeout_seconds" == "0.00" ]]; then
  echo "p2c7-benchmark: AI4MATH_P2C5_LEAN_TIMEOUT_SECONDS must be positive" >&2
  exit 2
fi

if [[ ! "$repeats" =~ ^[0-9]+$ ]] || [[ "$repeats" -lt 1 ]]; then
  echo "p2c7-benchmark: AI4MATH_P2C5_REPEATS must be a positive integer" >&2
  exit 2
fi

strategy_args=()
if [[ -n "${AI4MATH_P2C5_STRATEGIES:-}" ]]; then
  for strategy in ${AI4MATH_P2C5_STRATEGIES}; do
    strategy_args+=(--strategy "$strategy")
  done
fi

case_args=()
if [[ -n "${AI4MATH_P2C5_CASES:-}" ]]; then
  for case_id in ${AI4MATH_P2C5_CASES}; do
    case_args+=(--case "$case_id")
  done
fi

echo "p2c7-benchmark: direct Lean checker only"
echo "p2c7-benchmark: not a live /formalize latency benchmark"
echo "p2c7-benchmark: env_file=$env_file compose_file=$compose_file service=$api_service"
echo "p2c7-benchmark: lean_project_host_dir=$lean_project_host_dir timeout_seconds=$timeout_seconds repeats=$repeats"
echo "p2c7-benchmark: output_path=$output_path"
if [[ -n "${AI4MATH_P2C5_CASES:-}" ]]; then
  echo "p2c7-benchmark: selected_cases=${AI4MATH_P2C5_CASES}"
else
  echo "p2c7-benchmark: selected_cases=all"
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

echo "p2c7-benchmark: complete"
