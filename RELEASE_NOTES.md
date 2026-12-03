# DataScraper v1.0.0 release notes

DataScraper collects authorized website and API data locally. Version 1.0.0 is the first release under the [MIT License](LICENSE).

- Run seven built-in Actors for HTTP website collection, structured CSS extraction, product catalogues, image URLs, authorized APIs, URL discovery and specialized marketplace templates.
- Import, customize and export portable built-in configurations without packaging local credentials or datasets.
- Run bounded jobs from the dashboard and export local SQLite-backed datasets as JSON, JSONL or CSV.
- Extend the installed instance with trusted Python packages such as the Community Quote Collector.
- Run from a locked source checkout or build the default Docker Compose service locally. For keyword discovery, connect a separately managed, private SearXNG service. The optional SearXNG Compose overlay is withheld pending a maintained TLS build or verified backports.

The reference Community Quote Collector declares compatibility with DataScraper 1.x. Review the compatibility declarations of any Actors installed against earlier development builds. This source-only release includes the default local Docker build recipe. Browser-based collection and the Playwright driver are withheld while upstream security coverage is evaluated. Docker, wheel and prebuilt frontend artifacts have separate distribution and verification requirements.

Start with [installation](INSTALLATION.md), [the Actor examples](ACTOR_GUIDE.md) or [the developer contract](ACTOR_DEVELOPMENT.md). Review the [deployment boundary](SECURITY.md) and the [release verification record](PUBLIC_RELEASE_READINESS.md) before operating the service. Search engine coverage varies. Third-party Python Actors run with the operator's privileges. The dashboard is designed for one local trusted operator.
