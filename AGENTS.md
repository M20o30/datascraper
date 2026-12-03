# DataScraper repository instructions

- Read `PROJECT_SPEC.md`, `ARCHITECTURE.md`, and `DEVELOPMENT_PROGRESS.md` before resuming. Check Git status, preserve existing work, and continue from the last verified milestone.
- Keep the platform local-first and deterministic. Use Crawlee for crawler lifecycle and queues, Playwright for browser rendering, Pydantic for configuration, SQLite for persistent job and record data, and FastAPI at the application boundary.
- Keep Actor extraction independent of storage, jobs, HTTP routes, and dashboard code. Reuse proven dependency APIs and verify them against the locked versions.
- Default to loopback service binding. Allow only authorized sources. Enforce destination policy on redirects and browser subrequests, honor robots and source rate limits, and keep secrets out of logs and source code.
- Keep runtime storage, credentials, and collected data out of Git. Preserve existing datasets and imported originals. Require explicit confirmation for dataset deletion.
- Run `uv sync --locked`, then `uv run playwright install chromium` for setup. Run `uv run pytest` for tests and `uv run python -m datascraper` for startup once the entry point is available.
- Use deterministic, isolated fixture servers for regression tests. Record actual results, next work, and Git checkpoints in `DEVELOPMENT_PROGRESS.md`.
