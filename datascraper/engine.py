"""Run Actors through Crawlee's shared request lifecycle."""

import asyncio
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx2
from bs4 import BeautifulSoup
from crawlee import ConcurrencySettings, Request
from crawlee._utils.robots import RobotsTxtFile
from crawlee.configuration import Configuration
from crawlee.crawlers import BeautifulSoupCrawler, HttpCrawler, PlaywrightCrawler
from crawlee.crawlers._beautifulsoup._beautifulsoup_parser import BeautifulSoupParser
from crawlee.errors import (
    HttpClientStatusCodeError,
    HttpStatusCodeError,
    PersistentRateLimitError,
    ProxyError,
)
from crawlee.events import LocalEventManager
from crawlee.http_clients import HttpxHttpClient
from crawlee.request_loaders import ThrottlingRequestManager
from crawlee.storage_clients import FileSystemStorageClient
from crawlee.storages import KeyValueStore, RequestQueue

from .actor_core import CrawlTarget, link_url, redact_contacts
from .actors import Actor, CrawlInput, Extraction, Page
from .disk import InsufficientStorage, disk_full
from .images import ASSET_PATH, ImageInput, ImageStorageLimit, image_file_matches, save_image
from .network import USER_AGENT, DestinationDenied, DestinationPolicy, UpstreamProxy, egress_proxy
from .products import ProductInput, accepted_product, combine_product
from .source_actors import JSON_TYPES, DiscoveryInput, JsonApiInput, MarketplaceInput
from .storage import Store

MAX_DOCUMENT = 5 * 1024 * 1024
HTML_TYPES = {"text/html", "application/xhtml+xml"}


class InvalidExtraction(TypeError):
    """An Actor returned something other than Extraction."""


@dataclass
class CrawlState:
    store: Store
    job: str
    window_size: int
    last_request: dict[str, float] = field(default_factory=dict)


def cached_image_exists(root: Path, asset: dict) -> bool:
    name = asset.get("local_image_path", "")
    if not ASSET_PATH.fullmatch(name):
        return False
    path = root / name
    return (path.resolve().parent == (root / "images").resolve()
            and image_file_matches(path, asset["sha256"], asset["size_bytes"]))


def permitted_media(mime: str, types: tuple[str, ...]) -> bool:
    return mime in types or ("application/*+json" in types and mime.startswith("application/") and mime.endswith("+json"))


def request_enricher(config: CrawlInput):
    secrets = {}
    origin = None
    if isinstance(config, JsonApiInput):
        parts = urlsplit(config.start_urls[0])
        origin = (parts.scheme, parts.netloc)
        for header, environment in config.secret_headers.items():
            value = os.environ.get(environment)
            if not value or not value.isascii() or any(ord(character) < 32 or ord(character) > 126 for character in value):
                raise DestinationDenied("A configured API credential is missing or invalid")
            secrets[header] = value

    async def prepare(request: httpx2.Request):
        same_origin = (request.url.scheme, request.url.netloc.decode()) == origin
        if isinstance(config, JsonApiInput) and request.method == "POST" and not same_origin:
            raise DestinationDenied("POST endpoint redirected outside its configured origin")
        if isinstance(config, JsonApiInput) and same_origin and request.url.path != "/robots.txt":
            request.headers.update(config.headers)
            if request.url.scheme == "https":
                request.headers.update(secrets)
                if cookie := request.headers.get("cookie"):
                    request.extensions["crawlee_caller_cookie"] = (request.url, cookie)
        elif secrets:
            for header in secrets:
                request.headers.pop(header, None)

    return prepare


def browser_state(name: str | None, policy: DestinationPolicy) -> dict | None:
    if not name:
        return None
    directory = os.environ.get("DATASCRAPER_SESSION_DIR")
    if not directory:
        raise ValueError("Set DATASCRAPER_SESSION_DIR to use authorized browser sessions")
    root = Path(directory).resolve()
    path = root / f"{name}.json"
    if path.resolve().parent != root or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Browser session is missing or outside the configured session directory")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("Browser session must be a Playwright storage-state object")
    cookies = [item for item in data.get("cookies", []) if item.get("domain", "").lower().lstrip(".") in policy.hosts]
    origins = []
    for item in data.get("origins", []):
        try:
            policy.validate(item.get("origin", ""))
        except DestinationDenied:
            continue
        origins.append(item)
    return {"cookies": cookies, "origins": origins}


class BoundedStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream):
        self.stream = stream

    async def __aiter__(self):
        total = 0
        async for chunk in self.stream:
            total += len(chunk)
            if total > MAX_DOCUMENT:
                raise HttpClientStatusCodeError("Response exceeded the document limit", 413)
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


async def bound_response(response: httpx2.Response) -> None:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        await response.aclose()
        raise HttpClientStatusCodeError("Unsupported response compression", 415)
    response.stream = BoundedStream(response.stream)


def collection_policy(actor: Actor, config: CrawlInput, fixture_origin=None, *, use_upstream=False) -> DestinationPolicy:
    if actor.id == "discovery" and isinstance(config, DiscoveryInput) and config.local_searxng_port is not None:
        if os.environ.get("DATASCRAPER_SEARXNG_URL") != config.start_urls[0]:
            raise DestinationDenied("Local SearXNG requires a matching DATASCRAPER_SEARXNG_URL in the server environment")
        hosts = config.domains & {"127.0.0.1"}
        return DestinationPolicy(hosts, searxng_port=config.local_searxng_port)
    return DestinationPolicy(config.domains, fixture_origin, UpstreamProxy.from_environment() if use_upstream else None)


def allowed_requests(urls: list[str], policy: DestinationPolicy, depth: int, limit: int,
                     config: CrawlInput) -> list[Request]:
    results = []
    options = {}
    if isinstance(config, JsonApiInput) and config.method == "POST":
        options = {"method": "POST", "payload": config.payload(), "headers": {"Content-Type": "application/json"}}
    for url in urls:
        try:
            url = policy.validate(url)
        except DestinationDenied:
            continue
        request_options = options
        if policy.searxng_port is not None:
            _, _, page_number = urlsplit(url).query.partition("=")
            payload = urlencode({"q": config.searxng_query, "format": "json", "pageno": page_number})
            request_options = {"method": "POST", "payload": payload.encode(), "headers": {
                "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
            }}
        request = Request.from_url(url, unique_key=url, keep_url_fragment=False, **request_options)
        if request_options:
            request.no_retry = True
        request.crawl_depth = depth
        results.append(request)
        if len(results) >= limit:
            break
    return results


async def run_actor(
    actor: Actor, config: CrawlInput, work_dir: Path,
    save: Callable[[str, Extraction, int, list[CrawlTarget]], bool],
    failed: Callable[..., None],
    *, fixture_origin: tuple[str, str, int] | None = None, pages_remaining: int | None = None,
    frontier: list[dict] | None = None, timeout_seconds: int = 30, asset_root: Path | None = None,
    save_fallback: Callable[[str, Extraction], bool] | None = None,
    fallback_candidates: Callable[[], Iterable[tuple[str, dict, str | None]]] | None = None,
    state: CrawlState | None = None,
    check_space: Callable[[int], None] | None = None,
) -> bool:
    policy = collection_policy(actor, config, fixture_origin, use_upstream=True)
    local_search = policy.searxng_port is not None
    scoped_hosts = config.scoped_image_hosts if isinstance(config, MarketplaceInput) else frozenset()
    cdn_policy = replace(policy, hosts=policy.hosts | scoped_hosts, https_only_hosts=scoped_hosts)
    for url in config.seed_urls():
        policy.validate(url)
    storage_client = FileSystemStorageClient()
    configuration = Configuration(storage_dir=str(work_dir), purge_on_start=False)

    async def open_queue(*, alias=None, **_ignored):
        return await RequestQueue.open(alias=alias, configuration=configuration, storage_client=storage_client)

    queue = await open_queue(alias="seeds")
    throttler = ThrottlingRequestManager(
        inner=queue, domains=sorted(policy.hosts), request_manager_opener=open_queue,
        max_domain_stall=timedelta(seconds=30),
    )
    last_request = state.last_request if state else {}
    locks = {host: asyncio.Lock() for host in cdn_policy.hosts}
    if frontier is None:
        frontier = [{"url": url, "depth": 0, "stage": "page", "finished": False}
                    for url in config.seed_urls()[:config.request_budget]]
    targets = {row["url"]: CrawlTarget(row["url"], row["depth"], row.get("stage", "page"), row.get("candidate"))
               for row in frontier}
    outcomes = {row["url"]: row.get("outcome") for row in frontier if row["finished"]}
    stage_counts = Counter(state.store.frontier_counts(state.job)) if state else Counter(target.stage for target in targets.values())
    request_counts = sum(count for stage, count in stage_counts.items() if stage != "fallback")
    window_slots = max(0, state.window_size - len(targets)) if state else config.request_budget
    storage_error = False
    staged = isinstance(config, ProductInput)
    maximum = pages_remaining if pages_remaining is not None else config.request_budget
    timeout = timedelta(seconds=timeout_seconds)
    logger = logging.getLogger("datascraper.crawler")
    logger.disabled = True
    local_robots_read = False

    async def bound_local_response(response: httpx2.Response) -> None:
        nonlocal local_robots_read
        await bound_response(response)
        if response.request.url.path == "/robots.txt" and response.status_code == 200:
            (await response.aread()).decode("utf-8-sig")
            local_robots_read = True

    async with AsyncExitStack() as resources:
        if state:
            # SQLite owns recovery. Release Crawlee's cached stores for this disposable window.
            kvs = await KeyValueStore.open(configuration=configuration, storage_client=storage_client)
            resources.push_async_callback(kvs.drop)
            resources.push_async_callback(throttler.drop)
        proxy_url, browser_proxy = await resources.enter_async_context(
            egress_proxy(policy, allow_post=local_search or isinstance(config, JsonApiInput) and config.method == "POST")
        )
        client_options = {
            "proxy": proxy_url, "trust_env": False, "header_generator": None, "http2": False,
            "timeout": timeout_seconds, "headers": {"user-agent": USER_AGENT, "accept-encoding": "identity"},
        }
        client = HttpxHttpClient(**client_options, follow_redirects=not local_search,
                                event_hooks={"response": [bound_local_response if local_search else bound_response],
                                             "request": [request_enricher(config)]})
        asset_client = await resources.enter_async_context(HttpxHttpClient(
            **client_options, follow_redirects=False, event_hooks={"response": [bound_response]},
        ))
        cdn_client = asset_client
        if scoped_hosts:
            cdn_proxy, _ = await resources.enter_async_context(egress_proxy(cdn_policy))
            cdn_client = await resources.enter_async_context(HttpxHttpClient(
                **(client_options | {"proxy": cdn_proxy}), follow_redirects=False, event_hooks={"response": [bound_response]},
            ))
        handler_timeout = timeout
        if staged and config.download_images:
            handler_timeout += timedelta(seconds=min(300, config.max_images_per_product * (config.request_delay + timeout_seconds)))
        options = {
            "configuration": configuration, "storage_client": storage_client, "request_manager": throttler,
            "event_manager": LocalEventManager.from_config(configuration),
            "http_client": client, "max_request_retries": 2, "max_session_rotations": 0, "retry_on_blocked": False,
            "use_session_pool": False, "max_requests_per_crawl": maximum, "max_crawl_depth": config.max_depth,
            "request_handler_timeout": handler_timeout, "respect_robots_txt_file": True, "configure_logging": False,
            "concurrency_settings": ConcurrencySettings(
                min_concurrency=1, desired_concurrency=1, max_concurrency=config.concurrency,
            ), "_logger": logger,
        }
        if config.mode == "browser":
            crawler = PlaywrightCrawler(
                **options, fingerprint_generator=None, browser_type="chromium", headless=config.browser_headless,
                use_incognito_pages=True, navigation_timeout=timeout,
                browser_launch_options={
                    "proxy": browser_proxy, "chromium_sandbox": os.environ.get("DATASCRAPER_CHROMIUM_SANDBOX") == "1",
                    "args": ["--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                },
                browser_new_context_options={
                    "service_workers": "block", "accept_downloads": False, "user_agent": USER_AGENT,
                    "storage_state": browser_state(config.browser_session, policy),
                }, goto_options={"wait_until": "domcontentloaded"},
            )
        elif actor.media_types:
            crawler = HttpCrawler(**options, navigation_timeout=timeout)
        else:
            crawler = BeautifulSoupCrawler(**options, parser="lxml", navigation_timeout=timeout)

        async def wait_domain(url, crawl_delay=None):
            host = urlsplit(url).hostname
            async with locks[host]:
                loop = asyncio.get_running_loop()
                if host in last_request:
                    delay = max(config.request_delay, crawl_delay or 0)
                    await asyncio.sleep(max(0, last_request[host] + delay - loop.time()))
                last_request[host] = loop.time()

        def reserve(extra=0):
            nonlocal storage_error
            if check_space:
                try:
                    check_space(extra)
                except InsufficientStorage:
                    storage_error = True
                    crawler.stop("Storage reserve reached")
                    raise

        @crawler.pre_navigation_hook
        async def before_navigation(context):
            reserve()
            url = policy.validate(context.request.url)
            robots = await crawler._get_robots_txt_file_for_url(url)
            if local_search and not local_robots_read:
                raise HttpClientStatusCodeError("Local SearXNG robots.txt is unavailable", 415)
            if robots and not robots.is_allowed(url, USER_AGENT):
                raise HttpClientStatusCodeError("Disallowed by robots.txt for DataScraper", 470)
            await wait_domain(url, robots.get_crawl_delay(USER_AGENT) if robots else None)
            if config.mode == "browser":
                async def filter_route(route):
                    try:
                        policy.validate(route.request.url)
                    except DestinationDenied:
                        await route.abort("blockedbyclient")
                        return
                    if route.request.method not in {"GET", "HEAD"} or route.request.resource_type == "media":
                        await route.abort("blockedbyclient")
                        return
                    await route.continue_()

                await context.page.context.route("**/*", filter_route)

                async def close_socket(socket):
                    await socket.close()

                await context.page.context.route_web_socket("**/*", close_socket)

        assigned_images: dict[str, int] = {}
        assigned_bytes = state.store.job_image_bytes(state.job) if state and staged and config.download_images else 0
        image_cache: dict[tuple[DestinationPolicy, str], dict] = {}
        image_robots: dict[tuple[DestinationPolicy, str], RobotsTxtFile] = {}
        asset_lock = asyncio.Lock()
        product_lock = asyncio.Lock()

        async def asset_response(url, image_policy, image_client, *, check_robots=False):
            for _ in range(6):
                url = image_policy.validate(url)
                crawl_delay = await image_crawl_delay(url, image_policy, image_client) if check_robots else None
                await wait_domain(url, crawl_delay)
                response = await image_client.send_request(url, timeout=timeout)
                status = response.status_code
                if status in {301, 302, 303, 307, 308} and (target := link_url(url, response.headers.get("location", ""))):
                    url = target
                    continue
                return url, response
            raise DestinationDenied("Too many asset redirects")

        async def image_crawl_delay(url, image_policy, image_client):
            parts = urlsplit(url)
            robots_url = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
            key = (image_policy, robots_url)
            robots = image_robots.get(key)
            if robots is None:
                _, response = await asset_response(robots_url, image_policy, image_client)
                if 200 <= response.status_code < 300:
                    text = (await response.read()).decode("utf-8-sig", errors="replace")
                elif response.status_code in {404, 410}:
                    text = ""
                else:
                    raise DestinationDenied(f"Image robots.txt returned HTTP {response.status_code}")
                robots = await RobotsTxtFile.from_content(robots_url, text)
                image_robots[key] = robots
            if not robots.is_allowed(url, USER_AGENT):
                raise DestinationDenied("Image is disallowed by robots.txt")
            return robots.get_crawl_delay(USER_AGENT)

        async def fetch_image(url, document, image_policy, image_client):
            url = image_policy.validate(url)
            if document is not None and url == document.url and document.body is not None:
                return url, document.body, document.mime
            url, response = await asset_response(url, image_policy, image_client, check_robots=True)
            status = response.status_code
            if status in {401, 403, 407, 429, 451, 470}:
                raise DestinationDenied(f"Image returned HTTP {status}")
            if status != 200:
                raise ValueError(f"Image returned HTTP {status}")
            return url, await response.read(), response.headers.get("content-type", "").split(";", 1)[0].strip().lower()

        async def download_images(extracted: Extraction, document: Page | None = None):
            nonlocal assigned_bytes
            if not isinstance(config, (ImageInput, ProductInput)) or not config.download_images or asset_root is None:
                return
            diagnostics = Counter(extracted.diagnostics)
            for _, item in extracted.records[:config.max_records]:
                if staged:
                    images = [{"image_url": url, "source_url": item["image_sources"].get(url, item["source_url"])}
                              for url in item["image_urls"]]
                    item["images"] = images
                else:
                    images = [item]
                for image in images:
                    url = image["image_url"]
                    scoped = isinstance(config, MarketplaceInput) and config.uses_image_cdn(image["source_url"])
                    image_policy, image_client = (cdn_policy, cdn_client) if scoped else (policy, asset_client)
                    diagnostics["image_download_attempts"] += 1
                    try:
                        key = (image_policy, url)
                        asset = image_cache.get(key)
                        if asset is None and state:
                            asset = state.store.asset_receipt(state.job, scoped, url)
                            if asset and not await asyncio.to_thread(cached_image_exists, asset_root, asset):
                                asset = None
                        if asset is None:
                            reserve()
                            final_url, data, mime = await fetch_image(url, document, image_policy, image_client)
                            diagnostics["image_transfers"] += 1
                            async with asset_lock:
                                remaining = config.max_image_storage_mib * 1024 * 1024 - assigned_bytes if staged else None
                                reserve(len(data))
                                has_hash = ((lambda digest: state.store.has_asset_hash(state.job, digest))
                                            if state else assigned_images.__contains__)
                                asset = await asyncio.to_thread(
                                    save_image, asset_root, data, mime, config.max_image_bytes, remaining, has_hash,
                                )
                                digest = asset["sha256"]
                                if staged and not has_hash(digest):
                                    assigned_bytes += len(data)
                                asset["resolved_image_url"] = final_url
                                if state:
                                    state.store.save_asset_receipt(state.job, scoped, url, asset)
                                elif staged:
                                    assigned_images[digest] = len(data)
                        else:
                            diagnostics["image_reuses"] += 1
                        if len(image_cache) < 1000:
                            image_cache[key] = asset
                        image.update(asset, download_status="downloaded")
                        diagnostics["image_downloads"] += 1
                    except (ValueError, OSError, httpx2.HTTPError, HttpStatusCodeError, ProxyError) as exc:
                        if disk_full(exc):
                            raise InsufficientStorage("Unable to persist image data") from exc
                        image["download_status"] = "blocked" if isinstance(exc, DestinationDenied) else "failed"
                        image["download_error"] = type(exc).__name__
                        if isinstance(exc, DestinationDenied):
                            image["download_error_detail"] = str(exc)
                        diagnostics["image_download_failures"] += 1
                        diagnostics["image_storage_limits"] += int(isinstance(exc, ImageStorageLimit))
            extracted.diagnostics.update(diagnostics)

        def collect_targets(page, extracted, depth):
            nonlocal request_counts, window_slots
            planned = {}
            if depth < config.max_depth:
                planned.update((url, CrawlTarget(url, depth + 1)) for url in extracted.links)
            planned.update((url, CrawlTarget(url, depth + 1, "detail", data)) for url, data in extracted.details.items())
            next_stage = "listing" if staged and extracted.diagnostics.get("listing_pages") else page.stage
            for url in extracted.pagination:
                if url not in extracted.details:
                    planned[url] = CrawlTarget(url, depth, next_stage)
            saved = {row["url"]: row for row in state.store.frontier_matches(state.job, planned)} if state and planned else {}
            new_targets, requests = [], []
            for url, target in planned.items():
                row = saved.get(url)
                old = targets.get(url) or (CrawlTarget(url, row["depth"], row["stage"], row["candidate"]) if row else None)
                if old:
                    if (target.candidate and outcomes.get(url) != "saved" and (not row or row["outcome"] != "saved")
                            and (old.stage != "fallback" or target.candidate.get("name"))):
                        candidate = target.candidate
                        if old.candidate:
                            candidate = combine_product(candidate, old.candidate, config.max_images_per_product)
                        target = replace(old, candidate=candidate)
                        if not state or url in targets:
                            targets[url] = replace(target, candidate=None) if old.stage == "fallback" else target
                        new_targets.append(target)
                    continue
                stage_limit = getattr(config, f"max_{target.stage}_requests", None)
                limit_reached = stage_limit is not None and stage_counts[target.stage] >= stage_limit
                if limit_reached:
                    key = f"{target.stage}_limit_skips"
                    extracted.diagnostics[key] = extracted.diagnostics.get(key, 0) + 1
                has_request_budget = request_counts < config.request_budget
                if target.depth <= config.max_depth and not limit_reached and not has_request_budget:
                    key = "request_budget_skips"
                    extracted.diagnostics[key] = extracted.diagnostics.get(key, 0) + 1
                can_queue = has_request_budget and target.depth <= config.max_depth and not limit_reached
                allowed = allowed_requests([url], policy, target.depth, 1, config) if can_queue else []
                if allowed:
                    if window_slots:
                        requests.extend(allowed)
                        window_slots -= 1
                        targets[url] = target
                    request_counts += 1
                    stage_counts[target.stage] += 1
                elif target.candidate and target.candidate.get("name"):
                    status = "detail_limit" if limit_reached else "not_requested"
                    try:
                        policy.validate(url)
                    except DestinationDenied:
                        status = "destination_not_allowed"
                    target = replace(target, stage="fallback", candidate=target.candidate | {"detail_status": status})
                else:
                    continue
                if not state:
                    targets[url] = replace(target, candidate=None) if target.stage == "fallback" else target
                new_targets.append(target)
            return new_targets, requests

        @crawler.router.default_handler
        async def extract(context):
            url = policy.validate(context.request.loaded_url or context.request.url)
            response = context.response if config.mode == "browser" else context.http_response
            status = response.status if config.mode == "browser" else response.status_code
            mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if local_search and 300 <= status < 400:
                raise HttpClientStatusCodeError("Local SearXNG redirected the search request", 470)
            if local_search and not permitted_media(mime, JSON_TYPES):
                raise HttpClientStatusCodeError("Local SearXNG did not return JSON", 415)
            unchanged = status == 304 and isinstance(config, JsonApiInput)
            if not unchanged and not permitted_media(mime, actor.media_types or tuple(HTML_TYPES)):
                raise HttpClientStatusCodeError("Source returned an unsupported content type", 415)
            body = None
            if mime not in HTML_TYPES:
                body = await response.body() if config.mode == "browser" else context.parsed_content
                if len(body) > MAX_DOCUMENT:
                    raise HttpClientStatusCodeError("Response exceeded the document limit", 413)
                soup = BeautifulSoup("", "lxml")
            elif config.mode == "browser":
                for _ in range(config.scroll_steps):
                    await context.page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                    await context.page.wait_for_timeout(config.scroll_wait_ms)
                if config.wait_for_selector:
                    await context.page.locator(config.wait_for_selector).first.wait_for(timeout=8000)
                document = await context.page.content()
                if len(document.encode()) > MAX_DOCUMENT:
                    raise HttpClientStatusCodeError("Rendered HTML exceeded the document limit", 413)
                soup = BeautifulSoup(document, "lxml")
            elif actor.media_types:
                soup = await BeautifulSoupParser().parse(response)
            else:
                soup = context.parsed_content
            async with product_lock if staged else nullcontext():
                target = targets[context.request.url]
                page = Page(soup, url, status, mime, body, target.stage, target.candidate)
                extracted = Extraction([], [], diagnostics={"not_modified_pages": 1}) if unchanged else actor.extract(page, config)
                if not isinstance(extracted, Extraction):
                    context.request.no_retry = True
                    raise InvalidExtraction
                if local_search and extracted.diagnostics.get("invalid_records"):
                    raise HttpClientStatusCodeError("Local SearXNG returned an invalid JSON result list", 415)
                if config.redact_contact_details:
                    for _, record in extracted.records:
                        redact_contacts(record)
                    for record in extracted.details.values():
                        if record:
                            redact_contacts(record)
                await download_images(extracted, page)
                if staged and target.stage == "page":
                    for stage in ("listing", "detail"):
                        if extracted.diagnostics.get(f"{stage}_pages"):
                            stage_counts[stage] += 1
                next_targets, requests = collect_targets(page, extracted, context.request.crawl_depth)
                reserve()
                stop = save(context.request.url, extracted, context.request.retry_count, next_targets)
                outcomes[context.request.url] = "saved"
                if target.candidate:
                    targets[context.request.url] = replace(target, candidate=None)
            if stop:
                crawler.stop("Collection limit reached")
            elif requests:
                await crawler.add_requests(requests, wait_for_all_requests_to_be_added=True)

        @crawler.error_handler
        async def retry(context, error):
            nonlocal storage_error
            if storage_error or disk_full(error):
                storage_error = True
                context.request.no_retry = True
                crawler.stop("Storage reserve reached")
                return
            await asyncio.sleep(2 ** (context.request.retry_count - 1))

        @crawler.failed_request_handler
        async def reject(context, error):
            nonlocal storage_error
            if storage_error or disk_full(error):
                storage_error = True
                crawler.stop("Storage reserve reached")
                return
            if isinstance(error, HttpStatusCodeError):
                code = error.status_code
                message = f"HTTP {code}" if code not in {413, 415, 470} else error.message
                if local_search and code == 403:
                    message = "HTTP 403 from local SearXNG. Check that JSON search is enabled and the request is allowed."
                if local_search and code == 502:
                    message = "Local SearXNG is unavailable (HTTP 502)"
                category = "blocked" if code in {401, 403, 407, 429, 470, 451} else "failed"
            else:
                message = type(error).__name__
                if isinstance(error, InvalidExtraction):
                    message = "Actor extract() must return an Extraction"
                if local_search and isinstance(error, TimeoutError):
                    message = "Local SearXNG search timed out"
                category = "blocked" if isinstance(error, DestinationDenied) else "failed"
            url = context.request.url
            outcomes[url] = category
            if staged:
                failed(url, category, message, context.request.retry_count, targets[url].stage)
            else:
                failed(url, category, message, context.request.retry_count)

        @crawler.on_skipped_request
        async def skipped(url, reason):
            if reason == "robots_txt" and not storage_error:
                if local_search and not local_robots_read:
                    outcomes[url] = "failed"
                    failed(url, "failed", "Local SearXNG robots.txt is unavailable", 0)
                    return
                outcomes[url] = "blocked"
                if staged:
                    failed(url, "blocked", "Disallowed by robots.txt", 0, targets[url].stage)
                else:
                    failed(url, "blocked", "Disallowed by robots.txt", 0)

        try:
            seeds = [request for target in targets.values() if target.stage != "fallback" and target.url not in outcomes
                     for request in allowed_requests([target.url], policy, target.depth, 1, config)]
            if seeds and maximum:
                await crawler.run(seeds, purge_request_queue=False)
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
        except PersistentRateLimitError:
            failed("", "blocked", "Source continued to rate-limit requests", 0)
            return True
        if storage_error:
            raise InsufficientStorage("Collection stopped at the storage reserve")
        if staged and save_fallback and fallback_candidates:
            for url, candidate, outcome in fallback_candidates():
                reserve()
                status = {"blocked": "blocked", "failed": "request_failed"}.get(outcome)
                fields = candidate | {"detail_status": status or candidate["detail_status"]}
                extracted = Extraction([], [])
                if accepted := accepted_product(fields, config, extracted.diagnostics):
                    if config.redact_contact_details:
                        redact_contacts(accepted[1])
                    extracted.records.append(accepted)
                    await download_images(extracted)
                if save_fallback(url, extracted):
                    break
    return False
