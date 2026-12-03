# Develop a DataScraper Actor

An Actor receives a collected `Page` and validated inputs, then returns records and optional follow-up URLs. DataScraper runs the existing Crawlee and Playwright pipeline and owns jobs, requests, datasets, and exports. Keep extraction independent of database and HTTP server internals.

## Public contract

Import `Actor`, `CrawlInput`, `Extraction` and `Page` from `datascraper.actors`. The same module exposes `Selector`, `FieldSelector`, `clean`, `link_url`, `links` and `validate_selector` for common HTML extraction. A trusted importable Python module exports a list or tuple of `Actor` declarations in `ACTORS`.

| Component | Supported interface |
| --- | --- |
| Identity and display | Give each Actor a stable ID of at most 30 characters. Start with a lowercase letter and use lowercase letters, digits and single hyphens between segments. Add a name, description, and a nonempty `sources` tuple. Changing an ID breaks existing references to it. |
| Compatibility | Use PEP 440 for `version` and a version range in `requires_datascraper`, for example `>=1.0.0,<2`. The server skips incompatible declarations. Review and test any package that explicitly targeted the 0.1.x development line before enabling it on 1.x. |
| Input | Extend `CrawlInput`, keeping its common fields and their meaning. Add typed fields with Pydantic `Field` and validators. The registry checks that the input model can generate an object JSON Schema with the common fields. The API validates new inputs, and the worker validates stored inputs again on execution. |
| Execution | Define a short, synchronous `extract(page, config)` function that accepts both arguments positionally. Declare `modes` as a tuple containing `http`, `browser`, or both. Narrow the Pydantic `mode` field when your Actor has one mode so the dashboard offers the supported choice. The default media types are HTML. The existing `media_types` option can declare specific lowercase MIME types for other inputs. |
| Page context | `page.url`, `page.status`, `page.mime`, parsed `page.soup` and `page.provenance()` describe the fetched document. Non-HTML responses can provide `page.body`. The `config` object contains the validated job settings. Treat these arguments as per-call inputs. |
| Result | Return `Extraction([(identity, record), ...], links, pagination, diagnostics)`, supplying only the trailing fields you need. Use a stable, nonempty string identity and JSON-compatible record values. Include `page.provenance()` for source URL, canonical URL, HTTP status and timestamp. Same-job deduplication uses the identity. A Pydantic `output` model describes the row schema in the API. Validate or serialize against it in your extractor if you require strict row conformance at runtime. |

The loader warns about missing modules, malformed declarations, duplicate IDs and incompatible versions. Valid entries from the same module and later modules still register. A duplicate can never replace a built-in or an earlier accepted declaration. Runtime extraction should avoid side effects and tolerate changes in markup. Skip invalid items and count them, or raise an exception for an unusable page. The shared runner applies its ordinary retry and failure handling. [Python version specifiers](https://packaging.python.org/en/latest/specifications/version-specifiers/)

### Lifecycle, logs and limits

The server loads configured modules when the API process starts. It calls the extractor for each fetched document. A successful page saves records, follow-up URLs and a checkpoint together. The worker can revisit an uncommitted page after an interruption, so make extraction repeatable and derive identities from source content. Use the existing job controls for cancellation, resuming and retry. A synchronous extractor must return promptly because cancellation cannot preempt blocking Python inside the callback.

Page, request, depth, concurrency, delay, response-size, disk and record limits come from the shared runner and settings. It applies destination, robots and browser subrequest rules to requests made through its own pipeline. Resolve follow-up URLs with `link_url` or `links` and return them to the runner. Keep temporary memory and per-page processing bounded. The public callback gives document and input context. Job IDs, worker locks, storage handles and lifecycle hooks are internal to the application.

Use nonnegative integer values in `Extraction.diagnostics` with Actor-specific keys such as `quotes_skipped`. DataScraper aggregates them in job metrics from `GET /api/jobs/{id}`. The dashboard shows standard job progress and failure summaries. Use your module's Python logger for process-level messages and keep credentials, private URLs and response content out of logs. DataScraper owns the per-job event log.

## Create and test a package

Start with the [Community Quote Collector](examples/community/quote-collector/README.md). It uses a Pydantic selector field, a validator, and a declared output model. Use a `src/` package layout and include a `pyproject.toml`, a README and deterministic fixtures. Choose distinct distribution, import module and Actor IDs so your copy can run next to the example.

```python
from pydantic import Field, field_validator

from datascraper.actors import CrawlInput, Selector, validate_selector


class ArticleInput(CrawlInput):
    heading_selector: Selector = Field("article h1", title="Article heading selector")

    @field_validator("heading_selector")
    @classmethod
    def valid_heading(cls, value: str) -> str:
        return validate_selector(value)
```

Create a `Page` from representative offline HTML and assert the resulting rows, provenance, identities and follow-up URLs. Add tests for invalid inputs, missing matches and duplicate items. Use an isolated local HTTP fixture when testing the whole job path, including limits, cancellation or a dataset export. An ordinary production job still requires a permitted public destination. The dashboard handles common scalars, enums, string lists and object values. For advanced Pydantic schemas, submit structured inputs directly to `POST /api/jobs` and inspect `GET /api/actors/{id}/schema`.

Build a wheel with `uv build <package-directory>`, inspect it, then explicitly install it into the DataScraper environment. Document Python, host and optional library versions. Declare any extra dependencies in the package metadata and install them deliberately before enabling the module. Source installation may provision its declared build backend. DataScraper itself never installs plugin dependencies. The 1.x example uses Python 3.13. [Python packaging guide](https://packaging.python.org/en/latest/tutorials/packaging-projects/)

## Enable, disable and troubleshoot

Set `DATASCRAPER_ACTOR_MODULES` to the comma-separated import module names in the environment that launches DataScraper. Restart it and look under **Custom developer Actors**. Use `uv run --no-sync python -m datascraper` after explicitly installing the package. An exact `uv sync` can remove packages outside the project lock, so reinstall your reviewed Actor packages after a sync if necessary. [uv environment syncing](https://docs.astral.sh/uv/concepts/projects/sync/)

- If the Actor is missing, check the startup log, confirm you installed the package into the same environment, and compare `requires_datascraper` to the server version. A duplicate ID requires a different ID or removing the conflicting module from the list.
- To disable an Actor, remove its module from the list and restart. To uninstall, run `uv pip uninstall <distribution-name>` in the same environment after disabling it. Pause any schedules for an Actor you disable. Existing saved inputs and datasets stay available for later use or export.
- Enable the Actor again before resuming an interrupted run. A queued run without its Actor fails with an availability reason. A changed schema can reject old stored inputs. Keep the earlier package version available for old jobs, or update the preset and start a new run.
- The first portable template format covers built-in Actors. Developer Actors can use saved local inputs and the JSON job API.

## Trust and contribution

Enabling a module executes trusted Python with the DataScraper process's privileges. The module can access local files, environment variables and networks directly. Review both the package and its dependencies before installation. Use shared collection services for authorized sources, and treat data extracted from a page as untrusted content. App-side request checks constrain the shared crawler only. The platform offers no remote code upload or automatic repository execution.

For a GitHub pull request, fork the released repository, branch from the intended version, and add a small reviewable Actor package or integration. Include its unique ID, version range, allowed use cases, record shape, source permissions, test fixtures and verification commands. Omit credentials, browser sessions, collected datasets and generated files. Run the reference package and core regressions, then describe the tested modes and known limitations in the pull request.

Use `uv pip install --no-deps ./examples/community/quote-collector` and `uv run --no-sync pytest tests examples/community/quote-collector/tests` to verify the reference package in the locked development environment. With the reference Actor enabled in a running server, `uv run --no-sync python -m scripts.release_smoke --community` demonstrates its shared job, storage and JSON export path on the deliberately scrape-friendly Quotes sandbox. [Contribution checks](CONTRIBUTING.md) · [Reference package](examples/community/quote-collector/README.md)
