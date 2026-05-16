#!/usr/bin/env bash
set -euo pipefail

# Example localhost smoke for the VPS Compose deployment.
# This checks health, frontend static serving, and public/controlled auth
# behavior using a non-mutating candidate lookup. It does not call /formalize,
# OpenAI, Lean, or Loogle.

api_base="${AI4MATH_API_BASE_URL:-http://127.0.0.1:8000}"
frontend_base="${AI4MATH_FRONTEND_BASE_URL:-http://127.0.0.1:8080}"
expect_public_mode="${AI4MATH_EXPECT_PUBLIC_MODE:-true}"
fake_candidate_id="00000000-0000-0000-0000-000000000000"
tmp_body="$(mktemp)"

cleanup() {
  rm -f "$tmp_body"
}
trap cleanup EXIT

http_code() {
  curl -sS -o "$tmp_body" -w "%{http_code}" "$@"
}

expect_code() {
  local label="$1"
  local expected="$2"
  shift 2

  local code
  code="$(http_code "$@")"
  if [[ "$code" == "$expected" ]]; then
    echo "$label: HTTP $code"
  else
    echo "$label: expected HTTP $expected, got HTTP $code" >&2
    return 1
  fi
}

expect_not_code() {
  local label="$1"
  local rejected="$2"
  shift 2

  local code
  code="$(http_code "$@")"
  if [[ "$code" != "$rejected" ]]; then
    echo "$label: HTTP $code"
  else
    echo "$label: unexpected HTTP $code" >&2
    return 1
  fi
}

expect_code "backend-health" 200 "$api_base/health"
expect_code "frontend-root" 200 "$frontend_base/"

if [[ "$expect_public_mode" == "true" ]]; then
  expect_not_code "public-no-key" 401 "$api_base/candidates/$fake_candidate_id"
else
  expect_code "controlled-no-key" 401 "$api_base/candidates/$fake_candidate_id"
fi

if [[ -n "${AI4MATH_PRODUCT_KEY_FOR_SMOKE:-}" ]]; then
  expect_not_code "protected-with-product-key" 401 \
    -H "X-AI4Math-API-Key: ${AI4MATH_PRODUCT_KEY_FOR_SMOKE}" \
    "$api_base/candidates/$fake_candidate_id"
else
  echo "protected-with-product-key: skipped; set AI4MATH_PRODUCT_KEY_FOR_SMOKE"
fi

echo "smoke-vps: complete"
