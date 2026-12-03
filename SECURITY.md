# Security policy

## Report a vulnerability privately

Use **Security → Report a vulnerability** in the project repository once private vulnerability reporting is enabled. Until the public repository has that channel, contact the project owner through an existing private channel. Include the reviewed commit or version, OS and installation mode, affected component, expected behavior and a minimal description with synthetic data. Redact logs, URLs with secrets, authentication data and collected records. Please coordinate public disclosure with the maintainer. A supported-version and response policy can be set when the first release is published.

## Deployment boundary

DataScraper has no application-level authentication or multi-user isolation. It targets one trusted local operator. The source server binds to `127.0.0.1`. The Compose server listens inside its container and publishes only to host loopback. Keep both the dashboard and optional search service private. Other users or processes with access to the local endpoint or storage can act with that instance's permissions. Run DataScraper with a low-privilege account and restrict access to storage and browser profiles.

Requests are bounded by Actor configuration and destination policy. Public destinations are checked at resolution and connection time, including redirect hops and Chromium subrequests. Jobs honor robots and source-specific delays and request budgets. The local search exception is scoped to the explicitly selected SearXNG endpoint, and JSON API credential references are scoped to the original HTTPS origin. Browser requests can render untrusted content. Enable `DATASCRAPER_CHROMIUM_SANDBOX=1` where the host supports the Chromium sandbox, keep the browser updated, and use authorized sources. Chromium's Playwright default runs with its browser sandbox disabled. Review external sources and proxies before connecting them.

External Python Actors are explicitly installed and enabled trusted code. Module import and execution have the server process's privileges, including access to its files, environment and network. The Actor contract validates declared metadata and models. Only load code you have reviewed and trust. [Actor development guide](ACTOR_DEVELOPMENT.md)

Portable templates carry validated built-in inputs and remain inert on import. Configure credentials and private files locally and inspect an export before sharing it. Dataset exports can contain private source data. Spreadsheet exports apply formula escaping. Backup imports accept bounded stored or deflated archives and validate their supported contents. Back up and protect the entire storage directory and review imported data.

The v1.0.0 release contains source and the default local-build recipe. See [release readiness](PUBLIC_RELEASE_READINESS.md#security-triage-and-release-scope) for the Debian findings, the optional SearXNG overlay hold and the checks needed before distributing binaries.
