# DataScraper architecture

DataScraper is a modular monolith. A FastAPI process exposes the Actor registry and manages a bounded local worker. Jobs use validated Actor inputs, Crawlee request lifecycle and isolated queues, and a shared egress policy. Actor extractors yield structured records to the same SQLite persistence layer. The dashboard consumes the REST API.

- **Collection** uses Crawlee's BeautifulSoup crawler and Playwright crawler, with native queues, retry handling, browser pools, and throttling. Each run uses an authenticated loopback egress proxy. The proxy resolves and checks every destination before dialing the selected address, including HTTPS tunnel destinations. Chromium also applies a request routing policy.
- **Actors** own extraction and discovery rules and expose Pydantic schemas. The registry provides the same interface to Python and the API. HTML actors use parsed pages. For feeds, authorized JSON, and image payloads, the runner uses Crawlee's HTTP crawler with the same egress and request limits. Product profiles separate listing navigation from detail extraction.
- **External Actors** use the same page extraction contract and job pipeline. The API process imports only configured local modules, checks declarations and compatibility, and exposes accepted Actors through the existing schema API. Python modules run with the process's privileges. [Developer contract](ACTOR_DEVELOPMENT.md)
- **Persistence** uses SQLite for job and dataset state, records, execution metadata, discovered URLs, settings, schedules, and export history. Page records, stage metrics, discovered links, and listing candidates commit in one transaction. SQLite maintains counters and an index of unfinished requests. The worker dispatches windows of up to 512 requests to Crawlee and recreates a window from SQLite on resume. Product identities use source IDs and canonical or detail URLs. A detail page and its listing data produce one record, with a labeled listing fallback when enrichment is unavailable.
- **Product assets** use the shared network checks and domain delays. Mudah's opt-in CDN access has a separate image-only egress policy for two exact HTTPS hosts. The document and Chromium policies keep their configured hosts. Validated bytes are stored once by content hash. Per-job receipts let resume verify and reuse saved files before attempting a transfer. Each product holds its association and provenance.
- **Dataset exports** stream rows from a SQLite snapshot. Selected product datasets can be consolidated into a new dataset in short write transactions. The latest observation for an identity supplies its price, condition and image associations. Original batches retain earlier observations. Product ZIP exports can include validated files and accept a record range. Restorable backup archives retain their own size limits.
- **Operations** use one worker per storage root with an OS-level lock and lifecycle reconciliation. Collection and retained exports check the disk reserve. Collection stops at a resumable checkpoint when the reserve is reached. The scheduler commits each due job and its next occurrence together. The server binds to loopback and serves the built dashboard on the API port. Vite uses a separate port during development.

Implementation proceeds through environment setup, shared crawling, website/product/selector Actors, persistence and job recovery, additional Actors, API and dashboard integration, and packaging. Each milestone records verified behavior in `DEVELOPMENT_PROGRESS.md`.

## Upstream references

- [Crawlee Python release notes](https://github.com/apify/crawlee-python/releases)
- [Apify Actor lifecycle](https://docs.apify.com/sdk/python/docs/concepts/actor-lifecycle)
- [Playwright browser installation](https://playwright.dev/python/docs/browsers)
- [FastAPI application lifespan](https://fastapi.tiangolo.com/advanced/events/)
