# Offline Demo Runbook

This runbook demonstrates AI4Math without real OpenAI, real Loogle, or a real
Lean cache. It uses the mock LLM provider, disabled external retrieval, SQLite
persistence, and the benchmark runner's fake Lean checker path. The WSL
`/mnt/d` Mathlib performance issue only affects live Lean checks, not this
mock/fake offline path.

Commands below are Linux/WSL shell commands run from the project root.
PowerShell needs equivalent environment-variable syntax.

## Offline Demo vs Live Smoke

This offline runbook is for reproducible local demonstrations with no real
OpenAI-compatible request, no real Loogle request, and no required Lean cache.
It remains useful for tests, demos, and regression checks.

The backend also has a separate manual live smoke result: with server-side
OpenAI-compatible provider config, product API key auth, external retrieval
disabled, and `AI4MATH_LEAN_PROJECT_DIR` pointing to a prepared
Linux-filesystem Lake project, the odd-sum path reached `PASS_WITH_SORRY`,
`HIGH_CONFIDENCE`, human accept, `accepted_formalizations`, and later
`trusted_db` retrieval. That live result does not change this offline demo's
constraints: do not set or paste real keys here, do not enable Loogle, and do
not treat Lean `TIMEOUT` or `SYNTAX_ERROR` as a pass.

## Preconditions

- Create and activate a Python virtual environment.
- Install dependencies:

```bash
.venv/bin/python -m pip install -r requirements.txt
```

- Run commands from the project root.
- Do not set or paste `OPENAI_API_KEY`.
- Do not enable `AI4MATH_ENABLE_EXTERNAL_RETRIEVAL`.
- Do not use a `.env` file for this demo.
- A real Lean cache is not required for tests or benchmarks. The API path uses
  the configured Lean checker; for a fully offline API demo without a Lean
  cache, use the existing test harness or inject a fake checker as the tests
  do. Real Lean checking requires a prepared Lake project and
  `AI4MATH_LEAN_PROJECT_DIR`.

## Clean Workspace Check

```bash
git status --short
```

Expected for a clean checkout before the demo:

```text
```

Generated artifacts must not be committed:

- `ai4math.db` is a generated SQLite artifact and is ignored by git.
- `benchmarks/reports/` is ignored by git.
- Remove generated benchmark reports before preparing a commit.

Useful checks:

```bash
mkdir -p benchmarks/reports
find benchmarks/reports -maxdepth 1 -type f -print
git check-ignore ai4math.db benchmarks/reports/number_theory_smoke.json
```

## Run Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

Expected result: all tests pass with `OK`. These tests use mock/fake clients
for OpenAI, Loogle, and Lean-dependent paths.

## Start API Offline

Use explicit offline settings:

```bash
unset OPENAI_API_KEY
export AI4MATH_LLM_PROVIDER=mock
export AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
export AI4MATH_DATABASE_URL=sqlite:///./ai4math.db

.venv/bin/python -m uvicorn app.main:app --reload
```

This starts the API with the mock LLM provider and external retrieval disabled.
It does not prove real OpenAI or real Loogle integration works.

Important Lean note: the default API pipeline still invokes the Lean checker
for `/formalize`. If this machine does not have the Lean project cache ready,
use the offline ASGI smoke command below instead of a live Uvicorn demo, or
configure `AI4MATH_LEAN_PROJECT_DIR` for a real Lean demo. The checker timeout
defaults to 30 seconds; a real `import Mathlib` check can exceed that on first
load or cold cache. For a live Lean or live provider smoke test, use
`AI4MATH_LEAN_TIMEOUT_SECONDS=120` or `180`. On WSL, a project under `/mnt/d`
can be slower than one on the Linux filesystem; if checks remain consistently
slow, keep the Lean project/cache under a Linux path such as `$HOME/...` and
point `AI4MATH_LEAN_PROJECT_DIR` there. `TIMEOUT` is still a failed Lean hard
gate. This runbook does not migrate any Lean directories; use
`docs/lean-runtime-architecture.md` for manual live-check setup and direct
`lake env lean` smoke commands.

Hermetic full-flow smoke without a server or real Lean cache:

```bash
.venv/bin/python - <<'PY'
import asyncio
from tests.test_formalize_api import build_test_client

async def main():
    client, _provider = build_test_client()
    async with client:
        first = (await client.post("/formalize", json={
            "problem": "The sum of the first n odd numbers is n squared.",
            "language_hint": "en",
            "domain_hint": "number_theory",
            "max_candidates": 1,
        })).json()
        first_task = (await client.get(f"/formalize/{first['task_id']}")).json()
        first_candidate_id = first_task["best_candidate"]["candidate_id"]
        first_candidate = (await client.get(f"/candidates/{first_candidate_id}")).json()
        accepted = (await client.post(
            f"/review/{first_candidate_id}/accept",
            json={"accepted_by": "demo-reviewer", "notes": "offline demo accept"},
        )).json()
        second = (await client.post("/formalize", json={
            "problem": "For every natural number n, the sum of the first n odd numbers is n squared.",
            "language_hint": "en",
            "domain_hint": "number_theory",
            "max_candidates": 1,
        })).json()
        third = (await client.post("/formalize", json={
            "problem": "The sum of the first n odd numbers is n squared.",
            "language_hint": "en",
            "domain_hint": "number_theory",
            "max_candidates": 1,
        })).json()
        third_candidate_id = third["best_candidate"]["candidate_id"]
        rejected = (await client.post(
            f"/review/{third_candidate_id}/reject",
            json={"rejected_by": "demo-reviewer", "reason": "offline demo reject"},
        )).json()
    print({
        "first_status": first["status"],
        "first_candidate_id": first_candidate_id,
        "first_validation_verdict": first_candidate["validation_verdict"],
        "accepted_decision": accepted["decision"],
        "second_retrieved_sources": [
            item["source"] for item in second["retrieved_candidates"]
        ],
        "rejected_decision": rejected["decision"],
    })

asyncio.run(main())
PY
```

Expected output has `first_status` as `HUMAN_REVIEW`,
`first_validation_verdict` as `HIGH_CONFIDENCE`, an accepted decision, a
trusted retrieval source such as `trusted_db` on the second run, and a rejected
decision for the separate third candidate.

## Formalize Request

With Uvicorn running:

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -d '{
    "problem": "The sum of the first n odd numbers is n squared.",
    "language_hint": "en",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

The exact UUIDs are not fixed. Expected response shape:

```json
{
  "task_id": "uuid",
  "status": "HUMAN_REVIEW",
  "canonical_english": "For every natural number n, ...",
  "normalized_intent": {"domain": "number_theory"},
  "retrieved_candidates": [],
  "best_candidate": {
    "candidate_id": "uuid",
    "theorem_name": "number_theory_sum_first_n_odd_numbers",
    "lean_code": "import Mathlib\n\nset_option autoImplicit false\n\ntheorem ..."
  },
  "lean_check_result": {"passed": true, "classification": "PASS_WITH_SORRY"},
  "validation_score": 0.88,
  "validation_verdict": "HIGH_CONFIDENCE",
  "errors": []
}
```

Depending on local Lean availability, `status` can be `REJECTED` with a Lean
checker error. That is why the hermetic demo path above uses the fake checker.

## Inspect Task

Replace `<task_id>` with the returned task id:

```bash
curl -s http://127.0.0.1:8000/formalize/<task_id>
```

Expected fields include:

- `original_problem`
- `canonical_english`
- `normalized_intent`
- `retrieved_candidates`
- `candidates`
- `best_candidate`
- `lean_check_result`
- `validation_report`
- `validation_score`
- `validation_verdict`
- `errors`

## Inspect Candidate

Replace `<candidate_id>` with `best_candidate.candidate_id`:

```bash
curl -s http://127.0.0.1:8000/candidates/<candidate_id>
```

Expected fields include:

- `candidate_id`
- `task_id`
- `task_status`
- `theorem_name`
- `lean_code`
- `imports`
- `lean_check_result`
- `validation_runs`
- `validation_report`
- `validation_score`
- `validation_verdict`

## Human Review

Accept a reviewed candidate:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/accept \
  -H 'Content-Type: application/json' \
  -d '{
    "accepted_by": "demo-reviewer",
    "notes": "Matches the intended theorem statement."
  }'
```

Accept is allowed only when the latest validation verdict is `HUMAN_REVIEW` or
`HIGH_CONFIDENCE`. Accept writes a `human_reviews` record and promotes the
candidate into the trusted `accepted_formalizations` layer.

Reject a reviewed candidate:

```bash
curl -s http://127.0.0.1:8000/review/<candidate_id>/reject \
  -H 'Content-Type: application/json' \
  -d '{
    "rejected_by": "demo-reviewer",
    "reason": "Demo rejection path."
  }'
```

Reject records a human review decision and does not write trusted
`accepted_formalizations`.

Use separate fresh candidates for accept and reject demonstrations. A candidate
that has already been accepted cannot be rejected later.

## Trusted Retrieval Demo

1. Run `/formalize` for the odd-sum theorem.
2. Accept the best candidate.
3. Run `/formalize` again with a similar statement, keeping:

```bash
export AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
```

The second task should show `retrieved_candidates` with source `trusted_db`
when the accepted formalization has enough lexical overlap. This demonstrates
trusted retrieval from `accepted_formalizations`, not real Loogle.

## Benchmark Demo

```bash
.venv/bin/python -m benchmarks.runner \
  --dataset benchmarks/datasets/number_theory_smoke.jsonl
```

The JSON report defaults to:

```text
benchmarks/reports/number_theory_smoke.json
```

The reports directory is ignored by git. Inspect metrics such as:

- `total_cases`
- `lean_pass_rate`
- `validation_verdict_counts`
- `high_confidence_count`
- `average_validation_score`
- `expected_contains_pass_rate`

Remove the generated demo report afterward:

```bash
rm benchmarks/reports/number_theory_smoke.json
```

## Troubleshooting

### Port 8000 Already In Use

Run Uvicorn on another port:

```bash
.venv/bin/python -m uvicorn app.main:app --reload --port 8001
```

Then use `http://127.0.0.1:8001` in curl commands.

### Missing Dependency

Reinstall requirements:

```bash
.venv/bin/python -m pip install -r requirements.txt
```

### Accidentally Using OpenAI Provider

Return to offline mode:

```bash
unset OPENAI_API_KEY
export AI4MATH_LLM_PROVIDER=mock
```

Never paste an API key into this runbook, shell history examples, reports, or
test fixtures.

### Accidentally Using Loogle

Disable external retrieval:

```bash
export AI4MATH_ENABLE_EXTERNAL_RETRIEVAL=false
```

Do not run live Loogle smoke tests for this offline demo.

### Generated `ai4math.db` Appears

`ai4math.db` is expected when the API uses SQLite. It is ignored by git and
should not be committed.

### Generated Benchmark Report Appears

Reports under `benchmarks/reports/` are ignored. Remove demo reports after
inspection:

```bash
rm benchmarks/reports/*.json benchmarks/reports/*.md
```

## Scope Confirmation

- This offline demo does not prove live OpenAI works.
- This offline demo does not prove live Loogle works.
- This offline demo does not include a frontend.
- This offline demo does not generate proofs.
- This offline demo validates the theorem-statement flow with mock/fake
  offline components.
