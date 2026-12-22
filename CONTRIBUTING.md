# Contributing to StellarWeaver

## Development Setup

```bash
uv sync --locked --extra web --group dev
npm --prefix frontend ci
```

## Required Quality Gates Before Opening a PR

```bash
uv run ruff check src tests benchmark-site/scripts
uv run mypy src
uv run pytest -q tests/unit
uv run pytest -q -m eval_regression
npm --prefix frontend run build
```

## Evaluation Isolation Invariant

Daily Web Workbench and interactive CLI capabilities must never leak into benchmark evaluation profiles (`terminal-minimal`, `swe-python`). Do not refresh frozen baselines under `tests/fixtures/eval_regression/` unless an intentional, reviewed benchmark protocol change is being made.
