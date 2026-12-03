# Optional SearXNG

## Native setup in Ubuntu or WSL

Run SearXNG inside Ubuntu and keep DataScraper on Windows. This setup uses the documented source installation and foreground local web app. It needs Git, OpenSSL, and a working Python virtual environment in Ubuntu. If Ubuntu lacks `venv`, install it with `sudo apt-get install --no-install-recommends python3-venv`. The pinned source below was verified on Ubuntu 26.04.1 and Python 3.14.4. [SearXNG source installation](https://docs.searxng.org/admin/installation-searxng.html) · [WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking)

On a fresh setup, run these commands in Ubuntu.

```bash
set -eu
umask 077
searxng_home="$HOME/.local/share/datascraper-searxng"
searxng_revision=21ec6283bd8708c3a8c732a6e3d2bcc232957bba
mkdir -p "$HOME/.local/share"
mkdir "$searxng_home"
cd "$searxng_home"
git init -q src
git -C src remote add origin https://github.com/searxng/searxng.git
git -C src fetch --depth 1 origin "$searxng_revision:refs/remotes/origin/master"
git -C src switch --track -c master origin/master
python3 -m venv venv
venv/bin/python -m pip install --only-binary=:all: setuptools wheel pybind11 -r src/requirements.txt
venv/bin/python -m pip install --use-pep517 --no-build-isolation --no-deps -e src
venv/bin/python -m pip check

searxng_secret="$(openssl rand -hex 32)"
cat > settings.yml <<EOF
use_default_settings:
  engines:
    keep_only: [mwmbl, crossref]
general:
  debug: false
search:
  formats: [html, json]
server:
  bind_address: "127.0.0.1"
  port: 8888
  secret_key: "$searxng_secret"
  limiter: false
  public_instance: false
  image_proxy: false
outgoing:
  request_timeout: 8.0
  max_request_timeout: 12.0
engines:
  - name: mwmbl
    disabled: false
  - name: crossref
    disabled: false
    timeout: 8.0
EOF
unset searxng_secret
```

To start or restart the private service, open an Ubuntu terminal and run the following. Use `Ctrl+C` to stop a foreground instance. Keep the bind address on loopback. [SearXNG settings](https://docs.searxng.org/admin/settings/settings.html) · [Server options](https://docs.searxng.org/admin/settings/settings_server.html)

```bash
searxng_home="$HOME/.local/share/datascraper-searxng"
export SEARXNG_SETTINGS_PATH="$searxng_home/settings.yml"
cd "$searxng_home/src"
"$searxng_home/venv/bin/python" -m searx.webapp
```

From the Windows terminal you use for DataScraper, check the local JSON API and opt in for that process.

```powershell
curl.exe --noproxy "*" --fail --max-time 15 --data-urlencode "q=SQLite database" --data "format=json" http://127.0.0.1:8888/search
$env:DATASCRAPER_SEARXNG_URL = 'http://127.0.0.1:8888/search'
.\scripts\datascraper.ps1 start
```

In **Search and Discovery**, select **SearXNG (configured web search)** and enter the same endpoint as the sole start URL. For a small check, use `SQLite database`, one page, at most three records, and one concurrent request. Mwmbl provides general web results and Crossref provides scholarly metadata through the `!cr` engine selector. Follow each engine's quotas and access rules, and keep sensitive search terms out of jobs because enabled engines receive the queries. [Mwmbl API terms](https://developer.mwmbl.org/terms/) · [Crossref API access](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication)

The exact `DATASCRAPER_SEARXNG_URL` grants the Discovery Actor access to that HTTP loopback port for search and robots checks. The local provider rejects redirects. Other providers use the regular destination policy. If the service is down or returns an error, open the job log for details. You can omit the environment variable and use known URLs, website search, sitemaps, feeds, and authorized JSON endpoints independently.

To return to the default configuration, stop both processes. In the Windows PowerShell session, clear the setting with `Remove-Item Env:DATASCRAPER_SEARXNG_URL` and restart DataScraper. On Bash, use `unset DATASCRAPER_SEARXNG_URL`. SearXNG can be restarted later with the same private settings file.

The optional Compose overlay is withheld from v1.0.0 pending a maintained TLS build or verified backports. The upstream image used OpenSSL 3.6.5, whose upstream branch reached end of life. Use a separately managed service on a maintained TLS stack. [OpenSSL release lifecycle](https://www.openssl-library.org/roadmap/index.html)
