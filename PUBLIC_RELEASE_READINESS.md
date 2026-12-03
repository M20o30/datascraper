# DataScraper v1.0.0 release readiness

DataScraper and its separately installable Community Quote Collector are version 1.0.0 and use the [MIT License](LICENSE). The reference Actor supports DataScraper 1.x. The [source inventory](SOURCE_MANIFEST.txt) lists the files included in the source release.

## Verification

The prepared 1.0.0 runtime passed 124 tests on Windows 11 x64 and 124 on Ubuntu 26.04.1 x64 under WSL 2. The suite includes browser-based dashboard tests and the reference Actor package. The Windows production smoke completed HTTP, Chromium and Community Quote Collector jobs using isolated, authorized demo data. The default Compose stack was also verified on Docker Engine 29.1.3 and Compose 2.40.3. Its non-root, read-only runtime published the dashboard to loopback and preserved its exports across a restart. Hosted GitHub Actions for Windows Server 2025 and Ubuntu 24.04 is pending.

The finalized source archive passed all 124 tests in a disposable Linux container in 128.23 seconds, with SearXNG absent except where fixtures explicitly exercise it. Ruff, the locked dependency checks, the frontend build, and the default Compose and Dockerfile checks passed. The reference Actor wheel contains the approved MIT license and the matching SPDX expression. Docker deployment and persistence results above are from the prepared runtime image.

Release preparation uses a fresh repository with independent Git metadata and a reviewed source manifest. The staged file review checks for credentials, private email addresses, machine-specific paths, browser state, databases and collected data. [Installation](INSTALLATION.md) · [Templates](ACTOR_GUIDE.md) · [Actor development](ACTOR_DEVELOPMENT.md)

## Security triage and release scope

- **Dependency locks and browser.** The December 3, 2026 OSV check returned zero matches across 60 PyPI and 160 npm package-version pairs. Playwright 1.65.3 fixes its bundled cross-spawn issue (CVE-2026-137199) and includes Node.js 26.14.0 and Chromium 159.0.8154.6. The browser is a separate pinned component. Review current Chromium advisories and the announced Node.js December 9 security updates before tagging. [Playwright 1.65.3](https://github.com/microsoft/playwright-python/releases/tag/v1.65.3) · [Chrome security release](https://chromereleases.googleblog.com/2026/12/stable-channel-update-for-desktop.html) · [Node.js notice](https://nodejs.org/en/blog/vulnerability/december-2026-security-releases)
- **Debian build and runtime stages.** Exact amd64 package inventories were matched against Debian Bookworm's tracker. The runtime had 143 source packages, with 326 open and two undetermined findings. The dashboard builder had 63 source packages, with 116 open and one undetermined finding. The counts can overlap. Many findings have no assigned urgency. Neither signed APT simulation offered a further upgrade. The existing recipe picks up available packages at build time, including the six PAM, zstd and zlib updates validated for this candidate. [Debian tracker](https://security-tracker.debian.org/tracker/) · [PAM](https://security-tracker.debian.org/tracker/DLA-4941-1) · [zstd](https://lists.debian.org/debian-lts-announce/2026/11/msg00073.html) · [zlib](https://security-tracker.debian.org/tracker/DLA-4951-1)
- **Applicability.** Debian's two undetermined runtime entries concern a local PAM namespace path and a SQLite command-line recovery path. The Compose service has no login service and DataScraper uses Python's SQLite API for jobs and restores. The review also checked parser and browser dependencies. The Linux lxml wheel bundles libxml2 2.14.6. The feed parser creates a fresh parser per document, disables entity resolution and network fetching, and keeps DTD validation and recovery off. Recent libxml2 reports involve additional API paths such as reused validating readers and raw buffer helpers. This review and the package scans do not establish that every native dependency path is free of vulnerabilities. [PAM finding](https://security-tracker.debian.org/tracker/CVE-2025-8941) · [SQLite finding](https://security-tracker.debian.org/tracker/CVE-2026-119586) · [libxml2 findings](https://security-tracker.debian.org/tracker/source-package/libxml2)
- **Optional SearXNG.** The reviewed upstream image uses OpenSSL 3.6.5. Its upstream branch reached end of life, and maintained backports for this image were not established. The optional Compose overlay and image are withheld. Core DataScraper and the default Compose stack run independently. Private search remains available through a separately managed [SearXNG installation](SEARXNG.md) on a maintained TLS stack. [OpenSSL release lifecycle](https://www.openssl-library.org/roadmap/index.html)
- **Release decision.** This review identifies no blocker to publishing DataScraper's reviewed source. Publish a source-only release. Keep prebuilt containers, frontend bundles and wheels out of the release while their image or artifact-specific security and redistribution reviews remain open. The dashboard is a local, single-operator service. Playwright's Chromium sandbox is off by default and trusted external Actors run with application privileges. [Security policy](SECURITY.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## Publication procedure

Use the empty GitHub repository `M20o30/datascraper`, with `main` as the default branch and the description “Local-first web data collection with reusable Actors, portable templates, and SQLite exports.” Use private staging if the owner wants hosted verification before public visibility. Enable Dependabot alerts, push protection where available, and private vulnerability reporting when public. Once the Windows and Ubuntu jobs have run, require both checks on changes to `main`. [GitHub security settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-security-and-analysis-settings-for-your-repository) · [Private reporting](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository)

1. With separate publication approval, create an empty repository with the approved visibility. From this public release checkout, add the remote and push only the reviewed branch.

   ```sh
   git remote add origin https://github.com/M20o30/datascraper.git
   git push -u origin main
   ```

2. Check the hosted Windows and Ubuntu results and refresh the browser, Node and dependency advisories. Recheck the exact reviewed source, Git identity and intended visibility before tagging. Then publish the reviewed commit's source archive and the release notes.

   ```sh
   git tag v1.0.0
   git push origin refs/tags/v1.0.0
   gh release create v1.0.0 --verify-tag --title "DataScraper v1.0.0" --notes-file RELEASE_NOTES.md --repo M20o30/datascraper
   ```

   The GitHub release form also accepts the [release notes](RELEASE_NOTES.md). Use the source archives generated by GitHub.
