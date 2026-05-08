# AI4Math Backend Prototype

## Install

```bash
python3 -m pip install -r requirements.txt
```

## Run The API

The API uses the mock LLM provider by default. If you do not set
`AI4MATH_LLM_PROVIDER=openai`, it will not call the OpenAI API and does not
need `OPENAI_API_KEY`. Lean checking runs only when `/formalize` is called.

```bash
python3 -m uvicorn app.main:app --reload
```

## Use The Real OpenAI Provider

Install dependencies, then opt in explicitly with environment variables:

```bash
python3 -m pip install -r requirements.txt

export AI4MATH_LLM_PROVIDER=openai
export OPENAI_API_KEY="<your-openai-api-key>"
export AI4MATH_OPENAI_MODEL="gpt-5.5"
export AI4MATH_LLM_TEMPERATURE="0"
export AI4MATH_LLM_TIMEOUT_SECONDS="60"

python3 -m uvicorn app.main:app --reload
```

`AI4MATH_OPENAI_MODEL`, `AI4MATH_LLM_TEMPERATURE`, and
`AI4MATH_LLM_TIMEOUT_SECONDS` are optional. The model defaults to `gpt-5.5`,
temperature defaults to `0`, and timeout defaults to `60` seconds.

To return to the deterministic mock provider:

```bash
unset AI4MATH_LLM_PROVIDER
unset OPENAI_API_KEY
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
