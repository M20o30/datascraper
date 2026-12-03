# DataScraper project specification

DataScraper is a local-first web data collection platform for authorized sources. A local operator sets the Actor, source, extraction rules and job limits. The dashboard and API use one worker and an SQLite storage root. See [architecture](ARCHITECTURE.md) and [installation](INSTALLATION.md).

## First release scope

- Collect HTML over HTTP or Playwright Chromium, extract structured product data or CSS-selected fields, discover URLs, collect image references or validated downloads, and read authorized JSON APIs.
- Reuse a saved configuration or share a portable JSON template for a built-in Actor. Settings such as authorized session files and credentials stay local.
- View progress, cancel and resume jobs, and export datasets as JSON, JSONL or CSV. Dataset ZIP backups support verification and restoration.
- Run optional loopback SearXNG for keyword discovery. Review candidate URLs before passing them to collection Actors.
- Extend the installed application with explicitly enabled trusted Python Actors. The reference Quote Collector demonstrates registry, schema, execution and dataset integration. [Developer contract](ACTOR_DEVELOPMENT.md)

## Operating constraints

Keep services private, respect source permissions, robots and rate limits, and keep collected data and authentication state outside source control. Limit each crawl to authorized destinations and its configured budget. The application operates as a local single-user tool. Extensions run with the server process's privileges. [Security model](SECURITY.md)

## Release verification

Verify Windows and Ubuntu source installations, the dashboard build, the isolated fixture suite and the reference package. Record the exact tested environments and any additional configuration in [release readiness](PUBLIC_RELEASE_READINESS.md).
