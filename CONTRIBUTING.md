# Contributing

Install Python 3.12, Node 22, and Docker Desktop. Then run:

```powershell
uv sync --all-extras
uv run ruff check src tests
uv run pyright src
uv run pytest
cd web
npm ci
npm run build
```

Changes to the DSL require a golden fixture, a migration note, and an explicit
decision about approval invalidation. New PostgreSQL features are blocked until
their introspection, canonical fingerprint, compiler, sandbox, and drift behavior
are all tested.

Never include credentials, production samples, or model prompts containing
sensitive data in issues or fixtures.
