#!/usr/bin/env bash
set -euo pipefail

# Example non-mutating health check for the public VPS deployment.
# This checks only /health. It must not call /formalize.

health_url="${AI4MATH_HEALTH_URL:-https://leanformalizer.com/health}"
timeout_seconds="${AI4MATH_HEALTH_TIMEOUT_SECONDS:-10}"
tmp_body="$(mktemp)"

cleanup() {
  rm -f "$tmp_body"
}
trap cleanup EXIT

if [[ ! "$timeout_seconds" =~ ^[0-9]+$ ]] || [[ "$timeout_seconds" -lt 1 ]]; then
  echo "healthcheck: FAIL AI4MATH_HEALTH_TIMEOUT_SECONDS must be a positive integer" >&2
  exit 2
fi

http_code="$(curl -sS --max-time "$timeout_seconds" -o "$tmp_body" -w "%{http_code}" "$health_url" || true)"
body="$(tr -d '\n\r\t ' < "$tmp_body")"

if [[ "$http_code" == "200" && "$body" == *'"status":"ok"'* ]]; then
  echo "healthcheck: OK $health_url"
else
  echo "healthcheck: FAIL $health_url HTTP $http_code" >&2
  exit 1
fi
