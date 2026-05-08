# AI4Math Backend Prototype

## Install

```bash
python3 -m pip install -r requirements.txt
```

## Run The API

The Phase 3 API uses the mock LLM provider by default. It does not call a real
OpenAI provider. Lean checking runs only when `/formalize` is called.

```bash
python3 -m uvicorn app.main:app --reload
```

For real Lean checking, point the checker at a prepared Lake project:

```bash
export AI4MATH_LEAN_PROJECT_DIR="$HOME/ai4math-lean-checker-project"
python3 -m uvicorn app.main:app --reload
```

## Call `/formalize`

```bash
curl -s http://127.0.0.1:8000/formalize \
  -H 'Content-Type: application/json' \
  -d '{
    "problem": "前 n 个奇数之和等于 n 的平方。",
    "language_hint": "zh",
    "domain_hint": "number_theory",
    "max_candidates": 1
  }'
```

Inspect the stored in-memory task:

```bash
curl -s http://127.0.0.1:8000/formalize/<task_id>
```
