# Third-party notices

DataScraper and its reference Actor use the [MIT License](LICENSE). These upstream projects retain their own terms. The lockfiles list transitive dependencies and versions. Installed distributions and npm packages contain their own license files.

| Component | License | Upstream |
| --- | --- | --- |
| Crawlee for Python | Apache-2.0 | [Source](https://github.com/apify/crawlee-python) |
| Playwright for Python | Apache-2.0 | [Source](https://github.com/microsoft/playwright-python) |
| FastAPI | MIT | [Source](https://github.com/fastapi/fastapi) |
| Pydantic | MIT | [Source](https://github.com/pydantic/pydantic) |
| Beautiful Soup | MIT | [Source](https://www.crummy.com/software/BeautifulSoup/) |
| lxml | BSD-3-Clause, with separate notices for bundled libraries | [Source](https://github.com/lxml/lxml) |
| HTTPX and HTTPX2 | BSD-3-Clause | [HTTPX](https://github.com/encode/httpx) · [HTTPX2](https://pypi.org/project/httpx2/) |
| packaging | Apache-2.0 OR BSD-2-Clause | [Source](https://github.com/pypa/packaging) |
| Uvicorn | BSD-3-Clause | [Source](https://github.com/encode/uvicorn) |
| psutil | BSD-3-Clause | [Source](https://github.com/giampaolo/psutil) |
| React | MIT | [Source](https://github.com/facebook/react) |
| Vite | MIT | [Source](https://github.com/vitejs/vite) |
| TypeScript | Apache-2.0 | [Source](https://github.com/microsoft/TypeScript) |
| Tailwind CSS | MIT | [Source](https://github.com/tailwindlabs/tailwindcss) |
| Lucide | ISC | [License](https://github.com/lucide-icons/lucide/blob/main/LICENSE) |
| pytest | MIT | [Source](https://github.com/pytest-dev/pytest) |
| CPython | PSF License and bundled component terms | [License](https://docs.python.org/3/license.html) |
| Node.js | MIT and bundled component terms | [License](https://github.com/nodejs/node/blob/v24.22.3/LICENSE) |
| uv | MIT OR Apache-2.0 | [Source](https://github.com/astral-sh/uv) |
| Optional SearXNG | AGPL-3.0-or-later | [Source](https://github.com/searxng/searxng) |

The Python lock includes packages with separate terms, including MPL-2.0 for certifi. The npm dependency graph includes packages with MPL-2.0, CC-BY-4.0 and BlueOak-1.0.0 terms alongside MIT, BSD, Apache and ISC. Keep applicable license, attribution and source notices with redistributed artifacts. npm package metadata alone does not identify which files a build redistributes.

Chromium and its bundled components have their own [license and credits](https://chromium.googlesource.com/chromium/src/+/main/LICENSE). The Docker runtime also includes Debian packages with separate copyright notices under `/usr/share/doc`. SearXNG runs independently as an optional upstream service. Review the actual distribution contents before publishing artifacts such as a container image or compiled frontend.

The first release is scoped to source and build recipes. Dependency lockfiles identify packages fetched by users during installation. Anyone redistributing compiled frontend files, the Docker image or a wheel should inventory the actual artifact and supply applicable license texts, attribution, Apache notices and any source or relinking obligations. Publish only artifacts whose security review and redistribution requirements are complete.
