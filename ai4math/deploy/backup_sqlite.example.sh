#!/usr/bin/env bash
set -euo pipefail

# Example SQLite backup helper for the VPS deployment.
# It does not read env files and must not print secrets.

db_path="${AI4MATH_SQLITE_DB_PATH:-/opt/ai4math/data/ai4math.db}"
backup_dir="${AI4MATH_BACKUP_DIR:-/opt/ai4math/backups}"
retention_days="${AI4MATH_BACKUP_RETENTION_DAYS:-30}"
timestamp="$(date -u +%Y%m%d-%H%M%S)"
backup_file="${backup_dir}/ai4math-${timestamp}.db"

if [[ ! -f "$db_path" ]]; then
  echo "backup-sqlite: FAIL database not found: $db_path" >&2
  exit 2
fi

if [[ ! "$retention_days" =~ ^[0-9]+$ ]]; then
  echo "backup-sqlite: FAIL AI4MATH_BACKUP_RETENTION_DAYS must be a non-negative integer" >&2
  exit 2
fi

mkdir -p "$backup_dir"
chmod 700 "$backup_dir"

if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$db_path" ".backup '${backup_file}'"
else
  echo "backup-sqlite: WARN sqlite3 not found; using file copy fallback" >&2
  echo "backup-sqlite: WARN install sqlite3 for online backup and integrity_check" >&2
  cp "$db_path" "$backup_file"
fi

chmod 600 "$backup_file"

if command -v sqlite3 >/dev/null 2>&1; then
  integrity_result="$(sqlite3 "$backup_file" 'PRAGMA integrity_check;')"
  if [[ "$integrity_result" != "ok" ]]; then
    echo "backup-sqlite: FAIL integrity_check returned: $integrity_result" >&2
    exit 1
  fi
  echo "backup-sqlite: integrity_check ok"
else
  echo "backup-sqlite: integrity_check skipped; sqlite3 not installed"
fi

if [[ "$retention_days" -gt 0 ]]; then
  find "$backup_dir" -maxdepth 1 -type f -name 'ai4math-*.db' \
    -mtime +"$retention_days" -print -delete
else
  echo "backup-sqlite: retention disabled"
fi

echo "backup-sqlite: OK $backup_file"
