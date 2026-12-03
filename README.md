# DataScraper

DataScraper is a local-first platform for collecting data from authorized websites and APIs. Run a built-in Actor from the browser, save or share its configuration, and export the results from local SQLite storage. Developers can install trusted Python Actors to extend the platform.

- **Collection** includes HTTP and Chromium, CSS selectors, structured product data, feed and sitemap discovery, JSON APIs, and image collection.
- **Operations** include a persistent request queue, progress and logs, cancellation and resume, scheduled jobs, backups, and dataset exports.
- **Architecture** combines a React dashboard with FastAPI, Crawlee, Playwright, and SQLite. [Architecture](ARCHITECTURE.md)

[Installation and troubleshooting](INSTALLATION.md) · [Actor examples](ACTOR_GUIDE.md) · [Developer guide](ACTOR_DEVELOPMENT.md) · [Security](SECURITY.md) · [Release readiness](PUBLIC_RELEASE_READINESS.md)

## Install and run

Install uv and Node.js 24. The checkout pins Python 3.13.18 and locks the Python and frontend dependencies. The setup installs Chromium and builds the dashboard. The installation guide lists verified versions and platforms.

```powershell
.\scripts\datascraper.ps1 setup
.\scripts\datascraper.ps1 start
```

On Linux, use `sh scripts/datascraper.sh setup` and `sh scripts/datascraper.sh start`. See the [source installation guide](INSTALLATION.md#source-installation) for Chromium system libraries.

Docker is optional. Run `docker compose up --build --wait` to start the same application and create a named data volume. The dashboard is at [127.0.0.1:8000](http://127.0.0.1:8000) in either setup. Use `docker compose stop` to stop the container while retaining its data. [Docker deployment](INSTALLATION.md#docker-compose)

## Run a collection

1. Open **Actors → Website Crawler**. Enter `https://books.toscrape.com/`, choose HTTP, set **Maximum pages** to `1`, and select **Run Actor**.
2. When **Jobs** reports completion, select **View dataset**. Inspect the row and download JSON, CSV or JSONL.
3. Try the [structured website template](examples/templates/structured-website.json). In **Automation**, choose the file and **Import template**. Open the new configuration and run it when ready. [Practice sites](https://toscrape.com/)

The exact starting hostnames are the default allowlist. Add each authorized hostname explicitly if a collection needs extra hosts for redirects or assets. The crawler checks DNS results, blocks private and reserved destinations, respects robots rules for crawl requests, and enforces limits on document and connection sizes. Use source URLs without secrets.

Open **Jobs** to monitor counts and source restrictions, cancel queued or running jobs, or resume cancelled or interrupted jobs with a retained dataset. Open **Datasets** to preview records and download JSON, CSV, or JSONL. Product Scraper supports JSON-LD, Schema.org Microdata, Open Graph, reusable source profiles, and configurable selectors. It selects the Books to Scrape profile automatically on `books.toscrape.com`. Missing values remain empty. The CSS Selector Scraper accepts named rules such as `{"title": {"selector": "h2"}}`.

### Product and marketplace collection

1. Choose **Listings and details** to enrich listing cards, or **Listings only** for prices and other fields available on the catalogue page. For a custom source, set the listing card CSS selector and listing card fields. For example, `{"name":{"selector":"h2"},"product_url":{"selector":"a[href]"},"price":{"selector":".price"}}` associates each card with its detail URL. Set the detail page CSS marker and detail field rules for sources that need selectors in addition to structured product metadata.
2. Set a pagination selector or use the profile default. For a permitted JavaScript listing, use Browser mode with scroll steps and a suitable wait. Use **Starting page type** for strict listing or detail budgets on seed URLs. Auto mode classifies initial URLs as it reads them. The page limit counts successful documents, the crawl request limit counts terminal URL outcomes, and the record limit counts unique accepted products. Listing and detail limits also cap their routed URL stages. Retries, robots lookups and associated image transfers use the shared networking controls and are outside the product page counts.
3. Filter the final merged records by condition group, category, subcategory, location, currency, or price range. Add a currency when the same run covers sources with different currencies. `condition_group` groups new, used, refurbished, and unknown items. “Like new” and “open box” fall under used. The original condition, categories, location, dates, and price labels are retained when supplied. `price_type: advertised_listing` identifies the collection as asking-price data. A source may also supply an advertised pre-discount price.
4. Set **Maximum images per product** and optionally enable downloads. When the source exposes an original or larger `srcset` candidate on selected images, the extractor prefers that URL. Set image size and per-job unique-content storage limits. Add any authorized image hostnames to **Allowed domains** along with the collection hosts. Each download association tracks its found URL, provenance, outcome and, when available, its local content-addressed path and SHA-256.
5. The job shows listing pages, queued detail URLs, visits, extraction or access failures, and actual image progress. If a listing is available when a detail is blocked, missing, or outside a crawl budget, the record can be accepted with a `detail_status` that identifies the outcome. Inspect field completeness in **Datasets**. Use **Products + images ZIP** for metadata in `records.jsonl` alongside the downloaded files.

The Mudah and Carousell templates use structured product data, source URL patterns, and configurable detail, listing and pagination rules. Their current enrichment paths are verified on offline fixtures. The historical Mudah sample verified listing-level collection. Each live source needs permission and verification of its current HTML, pagination, and asset hosts.

For authorized Mudah image downloads, enable **Allow authorized Mudah image CDN** along with **Download image files**. It permits HTTPS image transfers on the two exact hosts `cdn.rnudah.com` and `img.rnudah.com` when the image was found on a Mudah page. For this option, keep **Allowed domains** scoped to your authorized document sources. The CDN option also checks the asset's robots rules, redirects, and source delay. A blocked association records the policy reason in `download_error_detail`.

Mudah detail diagnostics count fields found on each accepted detail page. Complete detail extraction requires a description, location, category, subcategory, publication date, brand, and model on that page. A partial record can still include values inherited from the listing. A label such as “Today 10:15” is preserved in `original_published_at` if the page lacks an unambiguous date.

The Mudah template recognizes linked next pages and numbered controls on its category and search routes. For button-only pagination, it requests the next indicated page using `o` while retaining the existing query filters. Explicit **Pagination CSS selector** settings take precedence. The run reports a mismatch if the returned controls identify a different page.

Marketplace contact redaction is enabled by default for new inputs. It removes common phone, email, and precise address forms from collected text before storage and keeps general location components such as town and state. This filtering applies to new records and staged listing data. Existing datasets and their exports retain their original contents.

### Large collection batches

- Start with 1,000 accepted records per batch and increase to 5,000 after checking coverage, rejection rates, image bytes, and elapsed time. Use HTTP where the source provides sufficient metadata. On a laptop, start at concurrency 1 and use the delay permitted by the source. Reuse a saved configuration with authorized category, region, or page-range seeds so a new batch starts where you intend.
- Record targets can reach 100,000. Page, total-request, listing, and detail limits can each reach 500,000. Set separate budgets for catalogue navigation, rejected products, and detail visits. For a batch targeting 1,000 products with a measured 70% acceptance rate, allow roughly 1,500 detail visits plus the listing requests needed to discover them.
- Collect image URLs first for a new source. For downloads, start with 1–3 images per product, 2 MiB per file, and a per-job image budget based on a measured sample. The product image budget can reach 4 GiB per job. Set **Minimum free disk space (MiB)** to 4096 or higher when several large exports will share the drive. Jobs that reach the reserve can resume after space is freed.
- In **Datasets**, select 2–50 product batches, enter a name, and consolidate to keep the latest timestamped observation for each product identity. The consolidated copy applies contact redaction and original batch files retain their earlier observations. Imported inputs need the normalized product fields and a collection timestamp with a time zone.
- Under **Export range**, choose the first matching row and maximum rows. Product ZIP supports metadata alone or metadata plus files. Text exports support up to 8 GiB, and product ZIP supports up to 16 GiB of expanded contents and 50,000 image files per archive. Use smaller ranges for image-heavy datasets. The restore upload limit for DataScraper ZIP backups remains 128 MiB.

### Search and Discovery

Use start URLs from multiple permitted sites with the same provider type. Website search can send keyword and category parameters and select result links and pagination with CSS. Sitemap and RSS/Atom providers support known-source discovery. Restrict the results by expected destination hostnames and URL fragments, then open a discovery dataset and use its URLs in **Product Scraper** or **Marketplace**. A handoff can load a batch of up to 100 results into a new Actor form for review.

An authorized generic JSON search endpoint can provide site-specific or web-wide results depending on its service. The SearXNG provider supports approved remote endpoints that permit JSON GET requests, and a private local instance using the JSON form POST API. Search coverage depends on the enabled engines. Search returns candidate URLs. Review source permission and rate limits before passing them to a collection Actor. [SearXNG Search API](https://docs.searxng.org/dev/search_api.html)

#### Optional local SearXNG on Windows with WSL 2

Search and Discovery can query a local SearXNG instance after you opt in. The base application also supports known URLs, feeds, sitemaps and authorized JSON endpoints. The [SearXNG guide](SEARXNG.md) covers native setup and shutdown.

### Actors and scheduling

| Actor | Configuration |
| --- | --- |
| Website Crawler | Enter starting URLs and select the fields to capture. Browser mode can scroll and wait for a CSS selector. |
| Product Scraper | Choose automatic source profiles or supply selectors, product links and pagination. Set category filters and mapping as needed. |
| CSS Selector Scraper | Provide an item container, named field selectors, and a pagination selector. Use **Sample preview** for a three-request, five-record run. |
| Search and Discovery | Choose known URLs, HTML website search, sitemap, RSS/Atom, generic JSON search, or an authorized SearXNG endpoint. |
| Image Collector | Supply pages or image URLs. Enable downloads to validate MIME type, file signature and size and store one file per content hash. The records preserve the page and image relationship and any license found. |
| Authorized JSON API | Supply a permitted read-only GET or JSON POST endpoint, an optional list path and field mapping, and either a next-URL path or numbered page parameter. Use dot-separated paths such as `results.items` or `attributes.name`. GET requests support explicitly supplied conditional headers. |
| Marketplace Adapter Templates | Choose Mudah, Carousell, or Custom and provide selectors appropriate to the permitted source. The included Mudah and Carousell profiles are offline templates with fixtures. Live integrations require permission and separate verification. |

Save Actor inputs from the Actor form, then open **Automation** to load or duplicate them, import or export portable JSON, or create an interval schedule. Schedules persist across restarts. After downtime, a schedule queues one run for missed intervals and advances to the next future occurrence. Disabling a schedule stops future runs. Queued jobs can be cancelled from **Jobs**. A failed or partial job can be retried into a new dataset. The [Actor and template guide](ACTOR_GUIDE.md) includes tested examples and shows which settings to supply locally.

### Credentials and networking

- For an authorized HTTPS JSON endpoint, map header names to local environment variable names in **Credential environment references**. For example, `{"Authorization":"DATASCRAPER_SECRET_EXAMPLE"}` refers to the entire authorization header value stored in that environment variable. Requests use the configured value only for the original HTTPS endpoint origin.
- Browser sessions can load authorized Playwright storage-state files from a private directory configured as `DATASCRAPER_SESSION_DIR`. Set the Actor's browser session name to the file name without `.json`. Keep that directory outside the repository and protect it with local filesystem permissions.
- Configure an authorized HTTP or HTTPS CONNECT proxy through `DATASCRAPER_UPSTREAM_PROXY` when needed. HTTPS is required for proxy credentials. Destination checks and DNS pinning still apply. Settings shows whether a proxy is configured and leaves its address and credentials in the local environment.
- Set page and request limits separately when failed requests should have their own budget. Settings caps page concurrency by mode, controls the timeout, minimum delay and log retention, and checks free space before a job starts.

## Storage and recovery

- Database and collected records live in `storage/datascraper.sqlite3`. Crawlee queues live under `storage/crawlee/`. Set the `DATASCRAPER_STORAGE` environment variable before startup to use another directory.
- JSON, CSV, JSONL, and ZIP exports are retained under `storage/exports/` and listed in the dataset's export history. Saved image files live in `storage/images/`. Search and column selection apply to JSON, CSV, and JSONL exports.
- To make a backup, open a dataset and choose **ZIP backup**. Include downloaded images when you want a portable copy. ZIP backups are retained under `storage/backups/`. In **Datasets**, select a backup and choose **Verify backup** or **Restore dataset**. Restoring creates a separate dataset. The archive contains a record count, schema version, timestamps, and SHA-256 checksums.
- Import JSON, JSONL, or CSV through **Datasets**. JSON imports are limited to 8 MiB. Use JSONL for larger files within the 128 MiB upload limit. The original file stays in its current location. For an off-device copy, manually copy the ZIP backup to your chosen storage.
- Dataset deletion requires typing the dataset name. Backups and export files remain available on disk after deletion.

## Extend an Actor

Install a reviewed Python Actor package into the DataScraper environment, then add its module name to `DATASCRAPER_ACTOR_MODULES` before starting the server. Compatible Actors appear under **Custom developer Actors** and use the shared crawler and dataset workflows. These packages run as trusted code with the server process's privileges. See the [developer contract](ACTOR_DEVELOPMENT.md) and the independently installable [Community Quote Collector](examples/community/quote-collector/README.md).

## Security and limitations

DataScraper is a single-user app with no account login. Keep the dashboard, API and search service private. Shared collection services check destinations and redirects, apply robots rules and enforce resource limits. A separately installed Actor is trusted Python and runs with the server process's privileges. [Security model and reporting](SECURITY.md)

The platform runs one worker per storage directory. Browser rendering requires compatible Chromium and OS libraries. Extraction quality depends on the source's markup and permissions. Built-in Actor templates support portable JSON, and developer Actors use local presets. See the [release readiness report](PUBLIC_RELEASE_READINESS.md) for tested environments and remaining work.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, test commands and pull request workflow. DataScraper is licensed under the [MIT License](LICENSE). Dependencies retain their [third-party terms](THIRD_PARTY_NOTICES.md).
