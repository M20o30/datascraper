# Community Quote Collector

This independently installable DataScraper Actor extracts quote and author pairs from authorized HTML pages. It uses the shared HTTP crawler for page access, robots rules, delays and pagination. The offline test fixture is included in this source directory.

## Install and register

Use DataScraper 1.x with Python 3.13. From the DataScraper root, install its locked dependencies, then explicitly install the reviewed example package in the same environment.

```powershell
uv sync --locked
uv pip install --no-deps ./examples/community/quote-collector
$env:DATASCRAPER_ACTOR_MODULES = 'datascraper_example_quotes'
uv run --no-sync python -m datascraper
```

On Bash, use `export DATASCRAPER_ACTOR_MODULES=datascraper_example_quotes`. An existing module list can contain multiple comma-separated names. The package uses the Pydantic dependency already present in the host. The installer may provision the declared setuptools backend in an isolated build environment for a source install. Use a reviewed wheel to install without a build step. The server loader imports only the explicitly configured modules. [uv environment syncing](https://docs.astral.sh/uv/concepts/projects/sync/)

## Run a small collection

In the dashboard, open **Actors → Custom developer Actors → Community Quote Collector**. Set **Starting URLs** to `https://quotes.toscrape.com/`, set **Maximum pages** to `1` and **Maximum unique records** to `2`, and select **Sample preview**. The practice site was built for scraping examples. The default selectors match its quote, author and next-page elements. Use your own selectors when adapting the Actor to another authorized site. [ToScrape sandbox](https://toscrape.com/)

Use **Jobs** to monitor the result and **View dataset** to inspect or export the rows. Each record contains `quote`, `author`, `source_url`, `canonical_url`, `status` and `collected_at`. The offline fixture yields the quote `Learn by making.` with author `Ada`. Missing quote or author text increments `quotes_skipped`. Identical quote and author pairs share an identity, so they produce one stored record across pages.

## Test and adapt

With the package installed in the DataScraper environment, run its tests from the DataScraper root.

```text
uv run --no-sync python -m pytest examples/community/quote-collector/tests
```

Copy this package directory, choose your own distribution name in `pyproject.toml`, rename the package under `src/`, and choose a unique Actor ID. Edit `QuoteInput`, `QuoteRecord`, and `extract_quotes` to fit your source. Update the fixture and assertions, build the wheel with `uv build <package-directory>`, then install it and enable its module name. Reinstall your source or wheel after changing the code. Keep the distribution version and Actor version aligned for this example, and declare the DataScraper versions you have tested. [DataScraper developer guide](../../../ACTOR_DEVELOPMENT.md)
