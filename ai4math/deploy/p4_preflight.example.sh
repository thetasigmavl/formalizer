#!/usr/bin/env bash
set -euo pipefail

# P4E deployment-readiness preflight.
# This is an offline/local smoke. It never sources .env.local, never reads or
# creates .env.production, never calls live providers, and never invokes Lean.
#
# Usage:
#   bash deploy/p4_preflight.example.sh
#   bash deploy/p4_preflight.example.sh --run-targeted-unittest

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/.." && pwd)"

if [[ $# -gt 0 ]]; then
  for arg in "$@"; do
    case "$arg" in
      .env.local|*/.env.local|.env.production|*/.env.production)
        echo "preflight: refusing env file argument: $arg" >&2
        exit 2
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
exec "$python_bin" "$repo_root/deploy/p4_preflight.py" --repo-root "$repo_root" "$@"
