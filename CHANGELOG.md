# Changelog

## 1.0.0

- Added locked Windows and Linux source installs, a loopback Docker Compose stack and optional private SearXNG.
- Documented the seven built-in Actors, portable configuration templates, dataset exports and the independently installable Community Quote Collector.
- Added Windows and Linux CI for dependency installation, Chromium, the dashboard build, lint and regression tests.
- Added cross-site write checks for browser navigation metadata, defensive response headers, and ZIP entry validation for dataset backups.
- Narrowed the Docker build context and reviewed dependency notices, private-data exclusions and release prerequisites.
- Updated the Playwright driver to 1.65.3 and verified the 1.x compatibility declaration of the Community Quote Collector.
- Licensed DataScraper and the reference Actor under MIT.
- Withheld the optional SearXNG Compose overlay pending a maintained TLS build or verified backports. A separate private SearXNG service can provide keyword discovery.

See the [v1.0.0 release notes](RELEASE_NOTES.md) and [development progress](DEVELOPMENT_PROGRESS.md) for verification details.
