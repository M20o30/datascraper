# DataScraper public release roadmap

DataScraper is a local-first web data collection platform for developers using authorized sources. SQLite keeps job and dataset state local. SearXNG is an optional service.

## Phase A · Optional keyword discovery

The Windows application can use a private SearXNG instance in Ubuntu on WSL 2. The existing Discovery Actor submits keyword searches, applies result filters, deduplicates normalized URLs, and persists candidate URLs for review or handoff. The setup uses the official SearXNG search API and stays on loopback. Installation and smoke-test instructions are in the [README](README.md#optional-local-searxng-on-windows-with-wsl-2). Verification results are in [Development progress](DEVELOPMENT_PROGRESS.md).

## Current Actor and extensibility audit

| Actor ID | What it supports today |
| --- | --- |
| `website` | HTTP or Chromium collection of selected page text, metadata, links and image URLs from authorized domains. |
| `product` | Structured product metadata and configurable listing, detail and pagination rules, with optional images and familiar product fields. |
| `css` | Declarative CSS item and field extraction, text and attributes, and linked pagination in HTTP or Chromium. |
| `discovery` | Known URLs, sitemaps, RSS and Atom, website search, generic JSON search and SearXNG. Discovery datasets expose candidate URLs for handoff. |
| `images` | Image URL and provenance extraction with optional validated, content-addressed downloads. |
| `json-api` | Authorized GET or read-only POST collection, field mapping, pagination and HTTPS credential references. |
| `marketplace` | A configurable listing-to-detail Actor with a Custom template and source-specific Mudah and Carousell fixtures. Live use of either named adapter requires source permission and verification. |

**Reusable configurations.** The Actor form saves and updates configurations. Automation opens, duplicates and schedules them. Built-in Actor configurations can travel between installations as version 1 JSON templates. An import validates the built-in Actor input and destination policy, then creates a separate preset without scheduling collection. Dataset export and backup continue to operate on collected data. [Actor and template guide](ACTOR_GUIDE.md) · [API routes](datascraper/api.py) · [Template format](datascraper/templates.py)

**Registration.** Built-ins and compatible external Actors share the central `ACTORS` registry. The operator installs reviewed Python packages and supplies explicit module names in `DATASCRAPER_ACTOR_MODULES`. The loader validates IDs, metadata, supported modes, schemas and DataScraper version ranges. It warns about a rejected module or entry and continues loading valid ones. Local imports run with the DataScraper process's privileges. [Actor registry](datascraper/actors.py) · [Developer contract](ACTOR_DEVELOPMENT.md)

**Schemas.** The Actor schema endpoint generates JSON Schema from the registered Pydantic model. The API validates job, preview, preset and schedule inputs through that model, and the worker revalidates stored job input. The dashboard builds forms from supported properties and uses JSON for object fields. Its renderer handles common scalar, enum and list inputs and has some Actor-specific controls. Nested references, unions and typed array items lack general form handling. A declared `Actor.output` is exposed as a schema; the persistence path does not apply that model to every Actor output. Product workflows apply their own validation. [Schema and input validation](datascraper/api.py) · [Worker](datascraper/jobs.py) · [Persistence](datascraper/storage.py)

**Infrastructure reuse.** Registered third-party Actors can use the existing API and generated forms, Crawlee HTTP execution, URL policy, job lifecycle, SQLite checkpoints, deduplication, datasets and exports. The generic contract is page-in and records, links and pagination out. Specialized behavior such as JSON POST credentials, image downloads and product staging is partly keyed to built-in model classes. An Actor that needs those capabilities currently depends on those models and their rules. [Crawler runner](datascraper/engine.py) · [Worker](datascraper/jobs.py) · [Persistence](datascraper/storage.py)

## Phase B · General-purpose collection templates

Completed. The [Actor and template guide](ACTOR_GUIDE.md) documents all seven existing Actors and provides seven small examples for website crawling, structured CSS extraction, product catalogues, image URLs, JSON APIs, supplied URLs and optional keyword discovery. Automation and the API handle versioned import and export, and Automation can duplicate a preset for editing. Verification covers a fresh storage root, Windows and Unix file conventions, invalid or unsupported input, secret exclusion, all seven example templates and operation without SearXNG. The portable format is scoped to built-in Actor inputs. Headers and credentials belong to local presets, and custom developer Actors continue to use the existing local registration path.

## Phase C · Public Actor contributions

Completed. The [developer guide](ACTOR_DEVELOPMENT.md) specifies the shared extraction contract, registration and versioning, the trusted-code boundary, and the contribution workflow. The [Community Quote Collector](examples/community/quote-collector/README.md) is separately installable and uses the existing job, schema and dataset infrastructure. The dashboard shows it under Custom developer Actors. Version 1 portable templates continue to cover built-in Actors. Output schemas describe records, and extractors can enforce them when their own use case requires it.

## Phase D · Installation, documentation and security

Prepared the local candidate and performed clean Windows and Ubuntu installs, dashboard builds, Chromium jobs, reference Actor installations and storage checks. Verified Docker and named-volume persistence on the private candidate. The source release withholds Chromium execution. Added local security hardening, Windows and Linux CI, bounded public demos, and operational and release documentation. The [readiness report](PUBLIC_RELEASE_READINESS.md) records tests, dependency and history audits, and the remaining publication decisions.

## Phase E · GitHub release preparation

- Finalize the separate MIT-licensed v1.0.0 source repository and verify Actor compatibility, third-party notices and the exact source contents.
- With owner authorization, verify hosted CI and enable private security reporting before the public release. Use the [release notes](RELEASE_NOTES.md) and [publication procedure](PUBLIC_RELEASE_READINESS.md#publication-procedure).
