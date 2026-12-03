# Install and operate DataScraper

DataScraper runs locally with one application server and SQLite. Source installs need Git, [uv](https://docs.astral.sh/uv/getting-started/installation/), and [Node.js](https://nodejs.org/en/download). The lockfiles pin application dependencies. Check the [release verification record](PUBLIC_RELEASE_READINESS.md) for exact tested platforms and tool versions.

## Source installation

Open a terminal in a fresh checkout of the reviewed source. Use one checkout and one application process per storage directory.

```sh
uv sync --locked
uv run playwright install chromium
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build
uv run python -m datascraper
```

These commands work in PowerShell and Bash. The repository selects Python 3.13. On Linux, Chromium also needs distribution libraries. On a fresh Playwright-supported Ubuntu host, install them with `uv run playwright install --with-deps chromium` after reviewing the OS package changes. Minimal Debian-based environments may also need `libatomic1` for the Playwright driver. See the [Playwright browser installation guide](https://playwright.dev/python/docs/browsers).

Open [the dashboard](http://127.0.0.1:8000/) and check [the health endpoint](http://127.0.0.1:8000/api/health). Stop the foreground process with Ctrl+C. SearXNG and custom Python Actors are optional. To install the reference Actor, follow the [package instructions](examples/community/quote-collector/README.md).

## Docker Compose

Install Docker Engine with Compose v2 and Buildx using your platform's supported instructions. Run from the checkout.

```sh
docker compose up --build --wait
docker compose ps
```

The dashboard uses the same loopback URL as the source installation. The application runs as UID 10001 with a read-only root filesystem and writes to a named volume mounted at `/data`. Use `docker compose stop` and `docker compose up --wait` to stop and resume. Keep the same Compose project name and directory to reuse its volume. The app's dataset backup and JSON, JSONL and CSV exports are available from **Datasets**. Preserve the named volume when removing containers. Removing the volume deletes the local data it contains.

If port 8000 is occupied, stop the competing process or set `DATASCRAPER_DOCKER_PORT` to another port in the current shell before running Compose. Set and use the same port when checking the dashboard. The Compose stack runs DataScraper independently. The [native SearXNG guide](SEARXNG.md) describes optional keyword discovery.

## Storage and troubleshooting

| Symptom | Check |
| --- | --- |
| Dashboard assets missing | Run the locked npm install and frontend build again from the checkout. Verify `frontend/dist/index.html` exists and restart the app. |
| Browser jobs report `TargetClosedError` or a missing browser executable | Run `uv run playwright install chromium` as the same user as the application. On Linux, check the OS dependencies. See the [Playwright system requirements](https://playwright.dev/python/docs/intro#system-requirements). |
| UI or API unreachable | Visit `http://127.0.0.1:8000/api/health`, check the foreground log or `docker compose logs datascraper` and verify the port is available. Use loopback access. |
| A new instance shows no datasets | Verify `DATASCRAPER_STORAGE` or the Compose project and volume selection. The source default is `storage/` under the current working directory. Use an explicit private path for independent instances. |
| Source returns a block, timeout, or no rows | Read **Jobs → Log**, check the source permissions and robots directives, and verify selectors with a small authorized sample. Respect a source's block and rate limit. |
| External Actor absent | Check the startup log, install the compatible package into the same `uv` environment, set `DATASCRAPER_ACTOR_MODULES`, and restart. See [Actor development](ACTOR_DEVELOPMENT.md). |
| Keyword search fails | Check the local JSON endpoint, exact configured URL and job log. See [SearXNG setup](SEARXNG.md). |

Any local search secrets, environment credentials, browser profiles and backups should remain outside the checkout. Stop the application before taking a consistent filesystem copy of its storage root. Use [the security guide](SECURITY.md) when choosing a deployment boundary.
