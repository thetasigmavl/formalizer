#!/usr/bin/env bash
set -euo pipefail

# Example VPS deployment env checker.
# Usage:
#   bash deploy/check_env.example.sh .env.production
#
# This script is a template. It may load the env file passed as the first
# argument, but it refuses .env.local and never prints secret values.

env_file="${1:-}"

if [[ -n "$env_file" ]]; then
  case "$env_file" in
    .env.local|*/.env.local)
      echo "Refusing to read .env.local" >&2
      exit 2
      ;;
  esac

  if [[ ! -f "$env_file" ]]; then
    echo "Env file not found: $env_file" >&2
    exit 2
  fi

  set -a
  # shellcheck disable=SC1090
  . "$env_file"
  set +a
fi

status=0

is_placeholder() {
  case "${1:-}" in
    ""|replace-*|"<"*|*".example"*) return 0 ;;
    *) return 1 ;;
  esac
}

require_non_placeholder() {
  local name="$1"
  local value="${!name:-}"

  if is_placeholder "$value"; then
    echo "$name: missing-or-placeholder"
    status=1
  else
    echo "$name: set"
  fi
}

require_exact() {
  local name="$1"
  local expected="$2"
  local value="${!name:-}"

  if [[ "$value" == "$expected" ]]; then
    echo "$name: ok"
  else
    echo "$name: expected-$expected"
    status=1
  fi
}

require_positive_number() {
  local name="$1"
  local value="${!name:-}"

  if [[ "$value" =~ ^[0-9]+([.][0-9]+)?$ ]] && awk "BEGIN { exit !($value > 0) }"; then
    echo "$name: positive"
  else
    echo "$name: missing-or-not-positive"
    status=1
  fi
}

require_bool() {
  local name="$1"
  local value="${!name:-}"

  case "$value" in
    true|false) echo "$name: ok" ;;
    *)
      echo "$name: expected-true-or-false"
      status=1
      ;;
  esac
}

count_product_keys() {
  local raw="${AI4MATH_API_KEYS:-}"
  local count=0
  local item

  IFS=',' read -r -a items <<< "$raw"
  for item in "${items[@]}"; do
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    if ! is_placeholder "$item"; then
      count=$((count + 1))
    fi
  done

  echo "AI4MATH_API_KEYS: count=$count"
  PRODUCT_KEY_COUNT="$count"
}

PRODUCT_KEY_COUNT=0

require_exact AI4MATH_LLM_PROVIDER openai
require_non_placeholder OPENAI_API_KEY
require_non_placeholder AI4MATH_OPENAI_BASE_URL
require_non_placeholder AI4MATH_OPENAI_MODEL
count_product_keys
case "${AI4MATH_REQUIRE_API_KEY:-}" in
  true)
    echo "AI4MATH_REQUIRE_API_KEY: controlled"
    if [[ "$PRODUCT_KEY_COUNT" -lt 1 ]]; then
      echo "AI4MATH_API_KEYS: required-for-controlled-mode"
      status=1
    fi
    ;;
  false)
    echo "AI4MATH_REQUIRE_API_KEY: public"
    require_exact AI4MATH_RATE_LIMIT_ENABLED true
    require_exact VITE_AI4MATH_PUBLIC_MODE true
    ;;
  *)
    echo "AI4MATH_REQUIRE_API_KEY: expected-true-or-false"
    status=1
    ;;
esac
require_exact AI4MATH_DATABASE_URL sqlite:////data/ai4math.db
require_exact AI4MATH_LEAN_PROJECT_DIR /lean-project
require_positive_number AI4MATH_LEAN_TIMEOUT_SECONDS
require_bool AI4MATH_LEAN_CHECKER_FAST_PATH_ENABLED
require_bool AI4MATH_LEAN_CHECKER_FAST_PATH_FALLBACK_ENABLED
require_exact AI4MATH_ENABLE_EXTERNAL_RETRIEVAL false

if [[ "$status" -eq 0 ]]; then
  echo "env-check: ok"
else
  echo "env-check: failed"
fi

exit "$status"
