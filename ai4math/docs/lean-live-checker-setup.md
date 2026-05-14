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

## Troubleshooting

- `AI4MATH_LEAN_PROJECT_DIR` must point to an existing directory.
- The directory must be a Lake project with `lean-toolchain`,
  `lake-manifest.json`, and either `lakefile.toml` or `lakefile.lean`.
- Use `AI4MATH_LEAN_TIMEOUT_SECONDS=180` for live smoke checks importing
  Mathlib, especially on first run or cold cache.
- Keep `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false` while testing this path.
- Do not treat `TIMEOUT` as a pass; semantic validation must continue to reject
  candidates that did not pass Lean.
