# Contributing

Use the [installation guide](INSTALLATION.md) to create a fresh development checkout. Keep collection fixtures deterministic and run tests against isolated storage and authorized fixtures. Avoid contributing live datasets, browser state, private logs, credentials or source profiles that rely on private access.

Before preparing a pull request, run the same checks as CI.

```sh
uv sync --locked
uv run playwright install chromium
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build
uv run ruff check .
uv pip install --no-deps ./examples/community/quote-collector
uv run --no-sync pytest tests examples/community/quote-collector/tests
```

Use [AGENTS.md](AGENTS.md) and [the architecture](ARCHITECTURE.md) for repository conventions. A change description should explain the problem, affected Actor or workflow, and the checks you ran. Keep unrelated changes out of the pull request and update the relevant guide when changing behavior.

To contribute an Actor, start with the [developer contract](ACTOR_DEVELOPMENT.md) and [Community Quote Collector](examples/community/quote-collector/README.md). Provide a versioned package, its declared input schema, deterministic fixtures, documented limitations and smoke-test steps. For template contributions, follow the [template guide](ACTOR_GUIDE.md) and check the exported JSON for portable inputs. Report security issues using [the private reporting process](SECURITY.md).
