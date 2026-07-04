# Operations Runbook

This runbook covers routine operational safety tasks for the public HTTPS VPS
deployment: SQLite backups, basic health checks, Docker log limits, and Nginx
log rotation checks.

Do not paste real secrets into this file, commit secret files, read
`.env.local`, print `.env.production`, or run live OpenAI, Loogle, or
`/formalize` smoke tests as part of routine operations.

## Paths

Default VPS paths:

```text
repo root:  /opt/ai4math/app/ai4math
SQLite DB:  /opt/ai4math/data/ai4math.db
backups:    /opt/ai4math/backups
```

Backups can contain submitted problems, generated Lean statements, validation
reports, review notes, and trusted formalizations. Treat backup files as
sensitive data and keep them out of git.

## Installed VPS Baseline

The public VPS baseline has the following operational safety items
installed and verified:

- `sqlite3` is installed on the VPS.
- Manual backup through `deploy/backup_sqlite.example.sh` succeeded.
- A backup file was created under `/opt/ai4math/backups`.
- `PRAGMA integrity_check` returned `ok` on the backup.
- Cron runs a daily SQLite backup at 03:17 with 14-day local retention.
- Cron runs a non-mutating `/health` check every five minutes.
- Docker `json-file` log limits are installed with `max-size=10m` and
  `max-file=5`.
- Docker was restarted and the AI4Math containers were force-recreated.
- Backend and frontend container log configs were verified as `json-file` with
  `max-file=5` and `max-size=10m`.
- Non-live checks passed after container recreation:
  `http://127.0.0.1:8000/health` returned `200 {"status":"ok"}`,
  `https://leanformalizer.com/health` returned `200 {"status":"ok"}`, and
  `https://leanformalizer.com/` returned frontend HTML `200`.
- Host Nginx logrotate config was checked with a logrotate dry-run/debug pass.
- No live `/formalize` smoke was run during ops installation.
- P1A Nginx abuse/cost guard is installed and verified for
  `https://leanformalizer.com`. It rate-limits the expensive exact
  `/formalize` start-work route at `3r/m` with `burst=2 nodelay`, caps per-IP
  connections at `10`, limits request bodies to `128k`, returns `429` for
  limit responses, keeps long `900s` timeouts for legitimate `/formalize`
  requests, keeps `/formalize/` as a lower-timeout read/polling path, and
  returns Nginx `404` for public `/review/`.

After one day, check backup and monitor output:

```bash
ls -lh /opt/ai4math/backups
tail -n 50 /opt/ai4math/backups/backup.log
tail -n 50 /opt/ai4math/backups/healthcheck.log
```

Routine health checks remain limited to `/health`; do not use `/formalize` for
cron or uptime monitoring.

## Formalization Timing Diagnostics

Each `/formalize` task includes a structured `timings` trace with numeric
durations for the main pipeline stages: canonicalization, normalization,
retrieval, formalization, Lean check, validation, and persistence. The trace is
for latency diagnosis only. It does not change Lean checking, semantic
validation, failure handling, or the human-review boundary for trusted writes.

When investigating the public deployment's roughly five-minute formalization
latency, inspect `timings.total_ms` and the slowest entry in `timings.stages`
before changing timeouts or optimizing code.

P2B profiling conclusion:

- The verified VPS baseline is 2 vCPU / 4 GB RAM / 80 GB SSD.
- P2A timing diagnostics are deployed and production SQLite has the `timings`
  column.
- The Lean/Mathlib cache is present: `/lean-project/.lake` is about 7.0G,
  `/lean-project/.lake/packages/mathlib/.lake/build` is about 6.1G, and the
  `.olean` count is about 8240.
- Direct Lean smoke checks used no LLM and no `/formalize`: only
  `import Mathlib`, a simple theorem statement with `by sorry`, and
  `lake env lean /tmp/...`.
- Observed direct/warm Lean elapsed times were about 488 seconds, 448 seconds,
  and 422 seconds.
- Docker stats during profiling showed memory around 1.5G-2.6G out of
  3.824GiB and active CPU during Lean work.

Conclusion: public Lean-backed `/formalize` requests can still take about
8-9 minutes end to end on the verified small VPS, dominated by Lean/Mathlib
runtime cost, specifically per-request Lean process startup plus
`import Mathlib` loading/checking. It is not primarily DNS, HTTPS, Nginx,
frontend, LLM provider, product key, or missing Mathlib cache. Keep-warm or
preheat alone is unlikely to reduce latency to seconds because repeated warm
runs still took several minutes. P2D async queue/polling fixes long-request
and browser UX risk, but does not reduce the 400-500s Lean check cost.

P2C operational design is documented in `docs/lean-runtime-architecture.md`.
Until implemented and proven, keep the subprocess checker as the production
default and rollback path. A future worker/service must have bounded queue
length, per-job timeout, readiness after warm startup, memory/process recycling,
deterministic failure reporting, and a one-step rollback to subprocess mode.
Do not use routine health checks or cron to call `/formalize`; direct checker
smoke for a future worker must be operator-approved and must not run live
OpenAI or Loogle requests.

P2C.5 through P2C.9 provide an operator-run direct checker benchmark and
offline decision flow for the experimental import strategy. This is not a
health check, cron job, public `/formalize` smoke, or production-default
change.
`deploy/benchmark_lean_import_strategy.example.sh` is a host-side wrapper that
must be run from the VPS repository root; it is not copied into the API Docker
image. Run it only during an operator-approved latency investigation:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/benchmark_lean_import_strategy.example.sh
```

The helper runs controlled theorem-statement snippets inside the API container
against `/lean-project` and compares `mathlib` with
`generated_with_mathlib_fallback`. It writes a JSON report under `/data` by
default with classifications, elapsed seconds, import attempts, fallback
frequency, case decisions, progress/partial-report metadata, and P2C.8 case
group information. It does not call LLM providers, Loogle, `/formalize`,
review endpoints, or trusted write paths.

List available cases without running Lean:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/benchmark_lean_import_strategy.example.sh --list-cases
# or:
AI4MATH_P2C5_LIST_CASES=1 \
bash deploy/benchmark_lean_import_strategy.example.sh
```

The default case group is `light`, suitable for quick smoke checks:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/benchmark_lean_import_strategy.example.sh
```

Select a case group explicitly:

```bash
AI4MATH_P2C_CASE_GROUP=representative \
bash deploy/benchmark_lean_import_strategy.example.sh
```

Select exact cases with comma-separated or whitespace-separated ids:

```bash
AI4MATH_P2C5_CASES="init_true,nat_arithmetic" \
bash deploy/benchmark_lean_import_strategy.example.sh
```

Case groups:

```text
light
  quick smoke cases: init_true, nat_identity, nat_arithmetic

representative
  light plus moderate Int/List/function cases; avoids known heavy fallback probes

heavy
  finset_odd_sum, generated_import_fallback_probe,
  invalid_import_module_fallback; can take many minutes per strategy

all
  every case; requires explicit operator choice
```

Operator guidance:

- prefer light cases first, such as `init_true` and `nat_arithmetic`
- do not run `heavy` or `all` as a routine check
- `finset_odd_sum`, `generated_import_fallback_probe`, invalid-module fallback
  probes, and other Mathlib-heavy cases can trigger long full-Mathlib or
  fallback checks and may produce little or no output for 10+ minutes
- P2C.8 progress output prints planned run count, current case, group,
  strategy, repeat index, start time, finish status, elapsed seconds, and
  fallback use
- partial reports include completed runs plus `completed`, `aborted`,
  `error_count`, `started_at`, `finished_at`, `planned_runs`, and
  `completed_runs`

The report classifies cases as:

```text
candidate_for_opt_in
fallback_required
not_ready
```

Analyze the benchmark JSON with the P2C.9 offline decision gate:

```bash
python -m app.lean.import_strategy_decision \
  /data/p2c8-lean-import-strategy.json \
  --output /data/p2c9-import-strategy-decision.json
```

The decision gate reads benchmark reports only. It does not run Lean, call
LLM providers, call Loogle, call `/formalize`, judge semantic equivalence, or
write trusted data. Only completed reports with paired `mathlib` and
`generated_with_mathlib_fallback` results, stable `PASS_WITH_SORRY`, no
generated fallback, no Lean failures, and a significant direct-checker speedup
on eligible case groups can become `limited_opt_in_candidate`.

Only a favorable P2C.9 decision plus explicit human/operator approval should
justify considering a limited VPS opt-in. If the experimental strategy fails,
times out, falls back frequently, has a nonzero exit or worker crash, or does
not show a clear direct-checker latency benefit, keep:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

If an approved limited experiment is enabled:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
```

Rollback is one environment change plus Compose restart:

```text
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
docker compose --env-file .env.production -f docker-compose.example.yml restart ai4math-api
```

Do not describe benchmark or decision-gate output as proof generation,
semantic correctness proof, or public `/formalize` latency evidence.

First verified P2C.5 VPS result:

```text
output_path: /data/p2c5-lean-import-strategy-20260607T052535Z.json
case: init_true
repeats: 1
timeout_seconds: 900
total_runs: 2
passed_runs: 2
fallback_runs: 0
generated_with_mathlib_fallback: PASS_WITH_SORRY, avg_seconds=9.966
mathlib: PASS_WITH_SORRY, avg_seconds=440.143
```

This proves the narrow-import strategy is promising for direct checker latency
on simple statements that do not need Mathlib. It does not prove public
`/formalize` is now fast because real LLM-generated candidates may still
include `import Mathlib`. Keep production default and rollback on
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`. P2C.6 now connects
prompt/candidate import suggestions to the existing safe checker path without
changing that default. P2C.7 adds the closer-to-real direct checker corpus and
decision report, still with full Mathlib fallback and unchanged failure
semantics. Do not treat direct checker benchmark output as live public
`/formalize` latency unless a separate live benchmark is explicitly run and
approved.

Partial P2C.7 representative VPS result:

```text
output_path: /data/p2c7-lean-import-strategy-20260607T113105Z.json
scope: direct Lean checker only; not live /formalize
total_runs: 4
passed_runs: 4
fallback_runs: 0

case: init_true
generated_with_mathlib_fallback: PASS_WITH_SORRY, avg_seconds=10.449, fallback=0
mathlib: PASS_WITH_SORRY, avg_seconds=436.374, fallback=0
decision: candidate_for_opt_in

case: nat_arithmetic
generated_with_mathlib_fallback: PASS_WITH_SORRY, avg_seconds=4.284, fallback=0
mathlib: PASS_WITH_SORRY, avg_seconds=403.974, fallback=0
decision: candidate_for_opt_in
```

This result shows simple Nat/Init theorem statements can drop from roughly
400-436 seconds to roughly 4-10 seconds in the direct checker benchmark under
safe generated imports. It is not public `/formalize` end-to-end evidence.
`finset_odd_sum`, `generated_import_fallback_probe`, and other heavier or
closer-to-real cases did not complete in this result, so do not claim all
common formalize requests speed up. P2C.9 is now implemented as the offline
decision gate over direct-checker benchmark JSON reports. P2C.10 closes this
runtime/import-strategy phase; the recommended next phase is P3A
Mathlib-grounded semantic validation.

## P1A Ingress Verification

The P1A ingress guard was verified with non-live public checks only. These
commands do not start formalization, spend provider budget, run Loogle, or run
Lean:

```bash
curl -fsS https://leanformalizer.com/health
curl -fsSI https://leanformalizer.com/
curl -s -o /tmp/ai4math-candidate-check.json -w "%{http_code}\n" \
  https://leanformalizer.com/candidates/00000000-0000-0000-0000-000000000000
curl -s -o /dev/null -w "%{http_code}\n" \
  https://leanformalizer.com/review/00000000-0000-0000-0000-000000000000/accept
```

Expected results:

- `/health` returns `200 {"status":"ok"}`.
- `/` returns frontend HTML `200`.
- fake `/candidates/<id>` reaches FastAPI and returns JSON `404`.
- public `/review/...` returns Nginx `404`.

Do not add `/formalize` to routine verification. Exact `/formalize` starts
expensive LLM and Lean work; `/formalize/` is only the task read/polling path.

## SQLite Backups

Install `sqlite3` on the VPS when possible:

```bash
sudo apt-get update
sudo apt-get install sqlite3
```

`sqlite3` enables SQLite online backup through `.backup` and allows
`PRAGMA integrity_check` on the backup file. If it is not installed, the helper
falls back to `cp` and prints a warning.

Manual backup:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/backup_sqlite.example.sh
```

Optional overrides:

```bash
AI4MATH_SQLITE_DB_PATH=/opt/ai4math/data/ai4math.db \
AI4MATH_BACKUP_DIR=/opt/ai4math/backups \
AI4MATH_BACKUP_RETENTION_DAYS=30 \
bash deploy/backup_sqlite.example.sh
```

Daily cron example:

```cron
17 3 * * * cd /opt/ai4math/app/ai4math && /usr/bin/env bash deploy/backup_sqlite.example.sh >> /opt/ai4math/backups/backup.log 2>&1
```

Keep `/opt/ai4math/backups` restricted, for example `chmod 700`, and keep
individual backup files `chmod 600`.

## Restore Outline

Restore only during an operator-controlled maintenance window:

```bash
cd /opt/ai4math/app/ai4math
docker compose --env-file .env.production -f docker-compose.example.yml down
cp /opt/ai4math/backups/ai4math-YYYYMMDD-HHMMSS.db /opt/ai4math/data/ai4math.db
chmod 600 /opt/ai4math/data/ai4math.db
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
AI4MATH_API_HOST_BIND=127.0.0.1 \
AI4MATH_API_HOST_PORT=8000 \
AI4MATH_FRONTEND_HOST_BIND=127.0.0.1 \
AI4MATH_FRONTEND_HOST_PORT=8080 \
docker compose --env-file .env.production -f docker-compose.example.yml up -d
```

If `sqlite3` is installed, check the restored file before restart:

```bash
sqlite3 /opt/ai4math/data/ai4math.db 'PRAGMA integrity_check;'
```

Expected output is `ok`.

## Health Checks

Use only the non-mutating `/health` endpoint for routine health checks. Do not
call `/formalize` from cron or uptime monitors, because that spends provider
budget and can run the live Lean checker.

Manual public health check:

```bash
cd /opt/ai4math/app/ai4math
bash deploy/healthcheck.example.sh
```

Override the URL for local or staging checks:

```bash
AI4MATH_HEALTH_URL=http://127.0.0.1:8000/health \
bash deploy/healthcheck.example.sh
```

Cron example:

```cron
*/5 * * * * cd /opt/ai4math/app/ai4math && /usr/bin/env bash deploy/healthcheck.example.sh >> /opt/ai4math/backups/healthcheck.log 2>&1
```

The helper requires HTTP `200` and a response body containing `status: ok`.

## Docker Log Limits

Configure Docker log size limits on the VPS host. Do not apply this from the
repo automatically; it is an operator-owned system setting.

Example `/etc/docker/daemon.json`:

```json
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "5"
  }
}
```

After changing Docker daemon settings, restart Docker during a maintenance
window and recreate containers if needed. Confirm with:

```bash
docker info --format '{{.LoggingDriver}}'
cd /opt/ai4math/app/ai4math
docker inspect --format '{{json .HostConfig.LogConfig}}' \
  "$(docker compose --env-file .env.production -f docker-compose.example.yml ps -q ai4math-api)"
```

Application logs must not contain provider keys or product keys. If a key
appears in logs, rotate it immediately and treat the affected logs as sensitive.

## Nginx Log Rotation

The host Nginx access and error logs should be covered by logrotate. Check
without modifying system files:

```bash
ls /etc/logrotate.d/nginx
sudo logrotate -d /etc/logrotate.d/nginx
```

Do not store Nginx logs in git. Access logs can contain IP addresses, paths,
query strings, and user-submitted request metadata, so treat them as operational
data with retention limits.

## Safety Boundaries

Routine operations must preserve the AI4Math trust boundaries:

- no real key is read, printed, or written by these helper scripts
- `.env.local` is not used for production operations
- `.env.production` remains on the VPS only and is not committed
- routine health checks do not call `/formalize`
- live OpenAI and Loogle calls are not part of backup or health monitoring
- theorem statements still require Lean checking
- Lean `TIMEOUT`, `SYNTAX_ERROR`, and other checker failures remain failures
- only human review can write trusted formalizations
- proof generation remains out of scope
