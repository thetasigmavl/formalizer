#!/usr/bin/env bash
set -euo pipefail

# P4G operator-only diagnostics.
# This helper never sources .env.local, never reads or creates .env.production,
# never calls live providers or /formalize, and never invokes Lean/Lake/Mathlib.
#
# Usage:
#   bash deploy/operator_diagnostics.example.sh
#   AI4MATH_DATABASE_URL=sqlite:////path/to/ai4math.db bash deploy/operator_diagnostics.example.sh
#   bash deploy/operator_diagnostics.example.sh --database-url sqlite:////path/to/ai4math.db
#   bash deploy/operator_diagnostics.example.sh --sqlite-backup /path/to/backup.sqlite3
#   bash deploy/operator_diagnostics.example.sh --fail-on-stale

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/.." && pwd)"

if [[ $# -gt 0 ]]; then
  for arg in "$@"; do
    case "$arg" in
      .env.local|*/.env.local|.env.production|*/.env.production)
        echo "operator-diagnostics: refusing env file argument: $arg" >&2
        exit 2
        ;;
    esac
  done
fi

has_database_arg=false
if [[ $# -gt 0 ]]; then
  for arg in "$@"; do
    case "$arg" in
      --database-url|--database-url=*)
        has_database_arg=true
        ;;
    esac
  done
fi

python_bin="${PYTHON:-}"
if [[ -z "$python_bin" ]]; then
  if [[ -x "$repo_root/.venv/bin/python" ]]; then
    python_bin="$repo_root/.venv/bin/python"
  else
    python_bin="python3"
  fi
fi

cd "$repo_root"

if [[ -z "${AI4MATH_DATABASE_URL:-}" && "$has_database_arg" == "false" ]]; then
  tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/ai4math-operator-diagnostics-XXXXXX")"
  trap 'rm -rf "$tmp_dir"' EXIT
  tmp_db="$tmp_dir/operator-diagnostics.sqlite3"
  AI4MATH_DATABASE_URL="sqlite:///$tmp_db" \
    "$python_bin" -m alembic -c "$repo_root/alembic.ini" upgrade head \
      >/dev/null 2>/dev/null
  exec "$python_bin" -m app.core.operator_diagnostics \
    --repo-root "$repo_root" \
    --database-url "sqlite:///$tmp_db" \
    "$@"
fi

exec "$python_bin" -m app.core.operator_diagnostics --repo-root "$repo_root" "$@"
