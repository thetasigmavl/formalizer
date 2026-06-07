# Lean Live Checker Setup

This runbook is for live `/formalize` smoke tests that run real Lean with
Mathlib. It does not change the LLM provider, does not require a real OpenAI
request, and does not relax validation: Lean `TIMEOUT` is still a failed hard
gate.

## Current Live-Validated Setup

The backend MVP live smoke passed the Lean hard gate with a prepared
Linux-filesystem Lake project:

```bash
export AI4MATH_LEAN_PROJECT_DIR=/home/theta/ai4math-lean-project
export AI4MATH_LEAN_TIMEOUT_SECONDS=180
```

With that setup, the odd-sum theorem candidate using parser-stable
`(Finset.range n).sum (fun k => 2 * k + 1)` syntax and `Nat` returned
`lean_status = PASS_WITH_SORRY`, `lean_passed = true`, and `error_count = 0`.
This confirms the local Lean checker path for the backend MVP. It does not
relax the rule that only `PASS_WITH_SORRY` passes; `TIMEOUT`, `SYNTAX_ERROR`,
and other Lean failures remain failed hard gates.

The public VPS deployment has also passed the Lean part of the full live
smoke through the Docker backend container. P2B profiling on the verified
2 vCPU / 4 GB RAM / 80 GB SSD VPS found that the Mathlib cache was present but
direct `import Mathlib` checks still took about 488, 448, and 422 seconds. The
current VPS timeout baseline is:

```dotenv
AI4MATH_LEAN_PROJECT_DIR=/lean-project
AI4MATH_LEAN_TIMEOUT_SECONDS=600
AI4MATH_LEAN_CHECKER_BACKEND=subprocess
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

The host directory `/opt/ai4math/lean-project` is mounted into the backend
container as `/lean-project`.

## Why WSL `/mnt/d` Times Out

The default checker project is:

```text
app/lean/project
```

That directory is a Lake project with `lakefile.toml`, `lean-toolchain`, and
`lake-manifest.json`. It is fine for development defaults, but on WSL a path
under `/mnt/c`, `/mnt/d`, or another mounted Windows filesystem can be much
slower for Lean/Mathlib. A live check that imports `Mathlib` touches many small
files and compiled artifacts, which is exactly the workload where Windows
filesystem mounts are usually worst. Cold Mathlib cache startup can also make
the first check much slower than later checks.

If canonicalization, normalization, and formalization succeed but
`lean_check_result.status = TIMEOUT`, the provider path is already connected.
Treat this as a local Lean project/cache performance or setup issue, not an
LLM key, model, base URL, auth, or Loogle issue.

The same diagnosis applies in containers: if the direct container smoke below
times out, fix the mounted Lean project/cache or the timeout budget before
debugging the LLM path.

## Recommended WSL Layout

Put the Lean project and its `.lake` cache on the Linux filesystem, for
example:

```bash
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS=180
```

The backend still generates theorem statements with `by sorry`; this only
changes where `lake env lean` runs.

## Prepare A Linux-Side Lean Project

Run these commands manually from WSL. They copy the checked-in Lean project
template, then prepare dependencies on the Linux filesystem. The dependency
commands can take time and may use the network; do not commit the generated
`.lake` directory or cache artifacts.

```bash
cd /mnt/d/ai4mathproject/ai4math
mkdir -p "$HOME/ai4math-lean-project"
cp -a app/lean/project/. "$HOME/ai4math-lean-project/"

cd "$HOME/ai4math-lean-project"
test -f lean-toolchain
test -f lakefile.toml
test -f lake-manifest.json

# Fetch/update dependencies if the project has not been prepared yet.
lake update

# Prefer Mathlib cache artifacts when available. If this is unavailable for
# the pinned Mathlib revision, use lake build and expect it to be slower.
lake exe cache get
# lake build
```

Then point AI4Math at the Linux-side project before starting Uvicorn:

```bash
cd /mnt/d/ai4mathproject/ai4math
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-project"
export AI4MATH_LEAN_TIMEOUT_SECONDS=180
python3 -m uvicorn app.main:app --reload
```

## Direct Lean Smoke

Before blaming `/formalize`, check Lean directly from the prepared project.
Create this file under the Linux-side Lean project:

```lean
import Mathlib

set_option autoImplicit false

theorem ai4math_lean_smoke (n : Nat) : n = n := by
  rfl
```

Then run:

```bash
cd "$HOME/ai4math-lean-project"
lake env lean Candidate.lean
```

If this direct command times out or fails, fix the local Lean project/cache
first. The backend checker runs the same command shape:

```text
lake env lean .ai4math_tmp/.../Candidate.lean
```

## VPS Container Lean Diagnostics

For Docker Compose VPS deployments, keep both Compose env mechanisms in the
command: `AI4MATH_ENV_FILE=.env.production` for the service `env_file` and
`docker compose --env-file .env.production -f docker-compose.example.yml ...`
for Compose variable substitution.

Check that the container is using the elan-managed Lake launcher:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'command -v lake'
```

Expected:

```text
/opt/elan/bin/lake
```

Use `sh -c` or `bash -c` for diagnostics. Do not use `bash -lc`; a login shell
can reset `PATH` and hide `/opt/elan/bin`.

The `/lean-project` mount should contain:

```text
lean-toolchain
lakefile.toml or lakefile.lean
lake-manifest.json
.lake/
```

Run direct Lean smoke inside the backend container only after the project and
cache are prepared:

```bash
cd /opt/ai4math/app/ai4math
AI4MATH_ENV_FILE=.env.production \
AI4MATH_DATA_DIR=/opt/ai4math/data \
AI4MATH_LEAN_PROJECT_HOST_DIR=/opt/ai4math/lean-project \
docker compose --env-file .env.production -f docker-compose.example.yml \
  run --rm ai4math-api sh -c 'cd /lean-project && lake env lean Candidate.lean'
```

This direct smoke passed on the verified VPS. The measured cold runtime was
about 488 seconds, with later warm runs about 448 and 422 seconds, which is
why the documented VPS timeout is 600 seconds.

## P2C Runtime Architecture Direction

The current checker starts a new Lean process for each candidate:

```text
sanitize candidate
  -> write .ai4math_tmp/candidate_*/Candidate.lean
  -> lake env lean .ai4math_tmp/candidate_*/Candidate.lean
```

P2C.1 implements the checker backend abstraction, and P2C.2 adds an
experimental JSON-lines worker backend framework. The default production
backend remains:

```dotenv
AI4MATH_LEAN_CHECKER_BACKEND=subprocess
```

The experimental worker is opt-in only:

```dotenv
AI4MATH_LEAN_CHECKER_BACKEND=worker
AI4MATH_LEAN_WORKER_COMMAND=replace-with-json-lines-worker-command
AI4MATH_LEAN_WORKER_STARTUP_TIMEOUT_SECONDS=30
AI4MATH_LEAN_WORKER_MAX_CHECKS=100
```

If `worker` is selected without `AI4MATH_LEAN_WORKER_COMMAND`, startup fails
closed. Unknown backend values also fail closed. The bundled reference
`app.lean.workers.subprocess_json_worker` is for protocol/parity experiments
only; it still delegates to `lake env lean` per request and is not expected to
reduce Mathlib latency. A real latency improvement still requires a native warm
Lean worker/server or equivalent runtime proven against the pinned
Lean/Mathlib version. The subprocess checker remains the rollback path.

P2C.3 did not add a real warm worker and makes no latency improvement claim.
The current blocker is that this repo has no proven native Lean API,
LSP/REPL-style adapter, or separate checker service that can reuse a loaded
Mathlib environment while preserving fresh per-candidate isolation, diagnostic
parity, timeout cancellation, crash restart, and memory bounds. The
`app.lean.warm_worker_feasibility` harness records those proof points without
running Lean. P2C.4/P2C.5/P2C.7 are operator-approved, non-live checker
experiments before any production worker/service enablement.

P2C.4 adds an experimental narrow-import strategy with full Mathlib fallback.
The default production behavior remains:

```dotenv
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

The opt-in benchmark mode is:

```dotenv
AI4MATH_LEAN_IMPORT_STRATEGY=generated_with_mathlib_fallback
```

In that mode the checker first tries safe generated top-level imports under
`Mathlib`, `Std`, or `Init`. If that attempt does not return
`PASS_WITH_SORRY`, or if generated imports are unsafe or missing, the checker
uses the full `import Mathlib` fallback and returns the fallback result. This
does not weaken the Lean gate and is not a guaranteed production latency fix.
The first P2C.5 VPS direct checker benchmark verified the minimal
`init_true` case only: `generated_with_mathlib_fallback` returned
`PASS_WITH_SORRY` in `9.966s`, while `mathlib` returned `PASS_WITH_SORRY` in
`440.143s`, with `fallback_runs=0`. This is promising for direct checker
latency, but it does not prove public `/formalize` is faster because real
generated candidates may still include `import Mathlib`. Production remains on
`AI4MATH_LEAN_IMPORT_STRATEGY=mathlib`. P2C.6 connects prompt/candidate
import suggestions to the existing safe checker path, but it still does not
enable the experimental strategy by default or prove public `/formalize`
latency. P2C.7 adds a closer-to-real direct checker benchmark corpus and
decision summary for Nat arithmetic, `Finset.range` finite sums, Int
arithmetic, List/function statements, fallback probes, and invalid generated
module probes. Run it only as a direct checker benchmark; do not benchmark it
by calling live provider paths or public `/formalize`.

P2C.9 adds the offline decision gate over P2C benchmark JSON reports:

```bash
python -m app.lean.import_strategy_decision \
  /data/p2c8-lean-import-strategy.json \
  --output /data/p2c9-import-strategy-decision.json
```

The report is a decision aid, not a production switch. Consider a limited
opt-in only if realistic cases show stable `PASS_WITH_SORRY`, no generated
fallback, no failures, low operational risk, and a significant direct-checker
speedup, and only after explicit human/operator approval. Any `TIMEOUT`,
`SYNTAX_ERROR`, import/type error, nonzero Lean exit, `OTHER_ERROR`, fallback
failure, or worker crash remains a failure. Production default and rollback
remain:

```dotenv
AI4MATH_LEAN_IMPORT_STRATEGY=mathlib
```

Any future worker must preserve the same result semantics: only
`PASS_WITH_SORRY` passes; `TIMEOUT`, `SYNTAX_ERROR`, import errors, unknown
identifiers, type errors, crashes, and protocol failures remain failed hard
gates. Worker checks must isolate candidates so previous declarations, options,
namespaces, or diagnostics cannot affect later requests. See
`docs/lean-runtime-architecture.md` for the design.

## Troubleshooting

- `AI4MATH_LEAN_PROJECT_DIR` must point to an existing directory.
- The directory must be a Lake project with `lean-toolchain`,
  `lake-manifest.json`, and either `lakefile.toml` or `lakefile.lean`.
- Use `AI4MATH_LEAN_TIMEOUT_SECONDS=180` for live smoke checks importing
  Mathlib, especially on first run or cold cache.
- Use `AI4MATH_LEAN_TIMEOUT_SECONDS=600` for the current small VPS baseline.
- Keep `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false` while testing this path.
- Do not treat `TIMEOUT` as a pass; semantic validation must continue to reject
  candidates that did not pass Lean.
