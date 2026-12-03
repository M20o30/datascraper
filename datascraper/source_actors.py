"""Known-source discovery, authorized JSON collection, and marketplace profiles."""

import json
import re
from dataclasses import replace
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from lxml import etree
from pydantic import Field, JsonValue, field_validator, model_validator

from .actor_core import (
    CrawlInput,
    Extraction,
    FieldSelector,
    Page,
    Selector,
    clean,
    link_url,
    links,
    validate_selector,
)
from .mudah import MUDAH_DETAIL_FIELDS, MUDAH_IMAGE_HOSTS, MUDAH_PAGE_HOSTS, mudah_details, mudah_pagination
from .network import canonical_host
from .products import ProductInput, ProductSelectors, product

Parameter = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_\[\].-]+$")]
JsonPath = Annotated[str, Field(max_length=250)]
FieldName = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")]
JSON_TYPES = ("application/json", "application/*+json")
XML_TYPES = ("application/xml", "text/xml", "application/rss+xml", "application/atom+xml")


def with_query(url: str, fields: dict[str, str]) -> str:
    parts = urlsplit(url)
    previous = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in fields]
    return urlunsplit(parts._replace(query=urlencode(previous + list(fields.items()))))


def path_value(data: object, path: str) -> JsonValue:
    if not path:
        return data
    for key in path.split("."):
        if isinstance(data, dict):
            data = data.get(key)
        elif isinstance(data, list) and key.isascii() and key.isdigit() and len(key) <= 8 and int(key) < len(data):
            data = data[int(key)]
        else:
            return None
    return data


def response_json(page: Page) -> JsonValue:
    try:
        return json.loads(page.body or b"", parse_constant=reject_nonfinite)
    except (ValueError, RecursionError):
        return None


def reject_nonfinite(value: str):
    raise ValueError("JSON contains a non-finite value")


class JsonApiInput(CrawlInput):
    mode: Literal["http"] = "http"
    method: Literal["GET", "POST"] = "GET"
    json_body: dict[str, JsonValue] | None = None
    query_parameters: dict[Parameter, Annotated[str, Field(max_length=500)]] = Field(default_factory=dict, max_length=30)
    records_path: JsonPath = ""
    field_map: dict[FieldName, JsonPath] = Field(default_factory=dict, max_length=100)
    identity_path: JsonPath = ""
    next_url_path: JsonPath = ""
    page_parameter: Parameter | None = None
    headers: dict[Annotated[str, Field(pattern=r"^(?i:accept|accept-language|user-agent|if-none-match|if-modified-since)$")],
                  Annotated[str, Field(max_length=300, pattern=r"^[ -~]*$")]] = Field(default_factory=dict, max_length=4)
    secret_headers: dict[
        Annotated[str, Field(pattern=r"^(?i:authorization|cookie|x-[a-z0-9-]+|api-key)$", max_length=80)],
        Annotated[str, Field(pattern=r"^DATASCRAPER_SECRET_[A-Z0-9_]+$", max_length=120)],
    ] = Field(default_factory=dict, max_length=8)

    def seed_urls(self) -> list[str]:
        fields = self.query_parameters
        if self.page_parameter:
            fields = {self.page_parameter: "1", **fields}
        return [with_query(url, fields) if fields else url for url in self.start_urls]

    @model_validator(mode="after")
    def check_options(self):
        if self.next_url_path and self.page_parameter:
            raise ValueError("Choose a next URL path or a numbered page parameter")
        if set(self.field_map) & {"source_url", "status", "collected_at", "canonical_url"}:
            raise ValueError("Field mapping cannot override source provenance")
        origins = {(parts.scheme, parts.netloc) for url in self.start_urls if (parts := urlsplit(url))}
        if self.method == "POST" and len(origins) != 1:
            raise ValueError("A POST collection must use one endpoint origin")
        if self.json_body is not None:
            encoded = json.dumps(self.json_body, ensure_ascii=False, allow_nan=False).encode()
            if self.method != "POST" or len(encoded) > 256 * 1024:
                raise ValueError("A JSON body requires POST and a maximum encoded size of 256 KiB")
        if self.secret_headers and (len(origins) != 1 or next(iter(origins))[0] != "https"):
            raise ValueError("Credential references require one HTTPS endpoint origin")
        return self

    def payload(self) -> bytes | None:
        if self.method != "POST":
            return None
        return json.dumps(self.json_body or {}, ensure_ascii=False, allow_nan=False).encode()


def api_json(page: Page, config: JsonApiInput) -> Extraction:
    body = response_json(page)
    selected = path_value(body, config.records_path)
    if not isinstance(selected, (list, dict)):
        return Extraction([], [], diagnostics={"invalid_records": 1})
    values = selected if isinstance(selected, list) else [selected]
    rows = []
    invalid = 0
    for item in values[:config.max_records + 1]:
        if not isinstance(item, dict) or len(item) > 180:
            invalid += 1
            continue
        data = {key: path_value(item, path) for key, path in config.field_map.items()} if config.field_map else item
        identifier = path_value(item, config.identity_path) if config.identity_path else None
        host = urlsplit(page.url).netloc
        identity = json.dumps(identifier if identifier is not None else data, sort_keys=True, ensure_ascii=False)
        rows.append((f"{host}#{identity}", data | page.provenance()))
    next_pages = []
    if config.next_url_path and isinstance(reference := path_value(body, config.next_url_path), str):
        if url := link_url(page.url, reference):
            next_pages.append(url)
    elif config.page_parameter and values:
        query = dict(parse_qsl(urlsplit(page.url).query))
        current = query.get(config.page_parameter, "1")
        if current.isascii() and current.isdigit() and len(current) <= 8:
            next_pages.append(with_query(page.url, {config.page_parameter: str(int(current) + 1)}))
    return Extraction(rows, [], next_pages, {"invalid_records": invalid})


class DiscoveryInput(CrawlInput):
    mode: Literal["http"] = "http"
    provider: Literal["urls", "sitemap", "rss", "website", "json_api", "searxng"] = "website"
    query: str = Field("", max_length=200)
    category: str = Field("", max_length=100)
    query_parameter: Parameter | None = None
    category_parameter: Parameter | None = None
    url_contains: str = Field("", max_length=200)
    url_excludes: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=30)
    result_domains: list[str] = Field(default_factory=list, max_length=30)
    result_link_selector: Selector = "a[href]"
    result_next_selector: Selector = '[rel~="next"][href]'
    records_path: JsonPath = ""
    url_path: JsonPath = "url"
    title_path: JsonPath = "title"

    @field_validator("result_domains")
    @classmethod
    def valid_domains(cls, domains: list[str]) -> list[str]:
        return list(dict.fromkeys(canonical_host(host.strip()) for host in domains))

    @field_validator("result_link_selector", "result_next_selector")
    @classmethod
    def valid_selectors(cls, selector: str) -> str:
        return validate_selector(selector)

    @model_validator(mode="after")
    def check_provider(self):
        if self.provider == "searxng" and not self.query.strip():
            raise ValueError("A SearXNG search requires a query")
        return self

    @property
    def local_searxng_port(self) -> int | None:
        if self.provider == "searxng" and len(self.start_urls) == 1:
            parts = urlsplit(self.start_urls[0])
            if parts.scheme == "http" and parts.hostname == "127.0.0.1" and parts.path == "/search" and not parts.query:
                return parts.port or 80
        return None

    @property
    def searxng_query(self) -> str:
        return " ".join(part for part in (self.query.strip(), self.category.strip()) if part)

    def seed_urls(self) -> list[str]:
        if self.local_searxng_port is not None:
            # The page number identifies the request in the durable queue. Search terms travel in the POST body.
            parameters = {"pageno": "1"}
        elif self.provider == "searxng":
            parameters = {"q": self.searxng_query, "format": "json", "pageno": "1"}
        else:
            parameters = {key: value for key, value in ((self.query_parameter, self.query),
                          (self.category_parameter, self.category)) if key and value}
        return [with_query(url, parameters) if parameters else url for url in self.start_urls]


def xml_sources(page: Page):
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
        root = etree.fromstring(page.body or b"", parser=parser)
    except etree.XMLSyntaxError:
        return [], [], 1
    if root.getroottree().docinfo.doctype:
        return [], [], 1
    name = etree.QName(root).localname
    if name == "sitemapindex":
        refs = root.xpath('./*[local-name()="sitemap"]/*[local-name()="loc"]/text()')
        return [], refs[:1000], 0
    if name == "urlset":
        refs = root.xpath('./*[local-name()="url"]/*[local-name()="loc"]/text()')
        return [(ref, None) for ref in refs[:10000]], [], 0
    if name not in {"rss", "feed", "RDF"}:
        return [], [], 1
    items = root.xpath('//*[local-name()="item" or local-name()="entry"]')
    found = []
    for entry in items[:10000]:
        candidates = entry.xpath('./*[local-name()="link"][not(@rel) or @rel="alternate"]')
        if candidates:
            node = candidates[0]
            title = entry.xpath('string(./*[local-name()="title"])')
            found.append((node.get("href") or node.text or "", title))
    return found, [], 0


def source_urls(page: Page, _config: DiscoveryInput):
    return [(page.url, clean(page.soup.title.get_text()) if page.soup.title else None)], [], 0


def source_xml(page: Page, _config: DiscoveryInput):
    entries, nested, invalid = xml_sources(page)
    return entries, [url for text in nested if (url := link_url(page.url, text))], invalid


def source_website(page: Page, config: DiscoveryInput):
    return [(tag.get("href"), clean(tag.get("title") or tag.get_text(" "), 300))
            for tag in page.soup.select(config.result_link_selector, limit=1000)], links(
        page.soup, page.url, config.result_next_selector
    ), 0


def source_search_api(page: Page, config: DiscoveryInput):
    searxng = config.provider == "searxng"
    values = path_value(response_json(page), "results" if searxng else config.records_path)
    if not isinstance(values, list):
        return [], [], 1
    paths = ("url", "title") if searxng else (config.url_path, config.title_path)
    entries = [(path_value(item, paths[0]), path_value(item, paths[1])) for item in values[:10000]]
    following = []
    if searxng and entries:
        previous = dict(parse_qsl(urlsplit(page.url).query)).get("pageno", "1")
        if previous.isascii() and previous.isdigit() and len(previous) <= 5:
            following.append(with_query(page.url, {"pageno": str(int(previous) + 1)}))
    return entries, following, 0


DISCOVERY_PROVIDERS = {
    "urls": source_urls, "sitemap": source_xml, "rss": source_xml, "website": source_website,
    "json_api": source_search_api, "searxng": source_search_api,
}


def discover(page: Page, config: DiscoveryInput) -> Extraction:
    entries, following, invalid = DISCOVERY_PROVIDERS[config.provider](page, config)
    entries_by_url: dict[str, str | None] = {}
    match = config.query.casefold() if not config.query_parameter and config.provider != "searxng" else ""
    category = config.category.casefold() if not config.category_parameter and config.provider != "searxng" else ""
    excludes = tuple(item.casefold() for item in config.url_excludes)
    for reference, title in entries:
        if not isinstance(reference, str) or not (url := link_url(page.url, reference)):
            continue
        if config.result_domains and urlsplit(url).hostname not in config.result_domains:
            continue
        title = title if isinstance(title, str) else None
        lower_url = url.casefold()
        text = lower_url + " " + (title or "").casefold()
        if config.url_contains.casefold() in lower_url and not any(part in lower_url for part in excludes) and match in text and category in text:
            entries_by_url[url] = entries_by_url.get(url) or title
    provenance = page.provenance()
    rows = [(url, provenance | {"url": url, "title": title, "provider": config.provider})
            for url, title in entries_by_url.items()]
    return Extraction(rows, [], following, {"invalid_records": invalid})


class MarketplaceInput(ProductInput):
    template: Literal["mudah", "carousell", "custom"] = "custom"
    redact_contact_details: bool = True
    allow_mudah_image_cdn: bool = Field(False, description="Allow authorized Mudah images on cdn.rnudah.com and img.rnudah.com.")
    query: str = Field("", max_length=200)
    query_parameter: Parameter | None = None

    def seed_urls(self) -> list[str]:
        if not self.query or not self.query_parameter:
            return self.start_urls
        return [with_query(url, {self.query_parameter: self.query}) for url in self.start_urls]

    @property
    def scoped_image_hosts(self) -> frozenset[str]:
        if self.template == "mudah" and self.download_images and self.allow_mudah_image_cdn and self.domains & MUDAH_PAGE_HOSTS:
            return MUDAH_IMAGE_HOSTS
        return frozenset()

    def uses_image_cdn(self, source_url: str) -> bool:
        return bool(self.scoped_image_hosts and urlsplit(source_url).hostname in MUDAH_PAGE_HOSTS)


def trade_template(prefix: str, detail_links: str, identity_path: str):
    fields = {field: FieldSelector(selector=f'[{prefix}-{marker}]') for field, marker in {
        "name": "title", "source_id": "id", "description": "description", "price": "price",
        "currency": "currency", "condition": "condition", "image": "photo", "location": "location",
        "category": "category", "subcategory": "subcategory", "brand": "brand", "model": "model",
        "availability": "availability", "advertised_original_price": "original-price",
    }.items()}
    fields["published_at"] = FieldSelector(selector=f'time[{prefix}-published]', attribute="datetime")
    details = ProductSelectors(
        item_selector=f'[{prefix}-detail]', product_link_selector=f'[{prefix}-listing] a[href],{detail_links}',
        pagination_selector=f'[rel~="next"][href],a[{prefix}-next][href]',
        product_fields=fields,
    )
    listings = ProductSelectors(item_selector=f'[{prefix}-card]', product_fields=fields | {
        "product_url": FieldSelector(selector=f'a[{prefix}-link][href],{detail_links}'),
    })
    return details, listings, identity_path


MARKETPLACE_TEMPLATES = {
    "mudah": trade_template("data-mudah", 'a[href$=".htm"]', r"-(\d{5,})\.htm$"),
    "carousell": trade_template("data-carousell", 'a:is([href^="/p/"],[href*=".carousell.com/p/"])', r"^/p/[^/]+-(\d{5,})/?$"),
}


def marketplace(page: Page, config: MarketplaceInput) -> Extraction:
    profile, listing, identity_path = MARKETPLACE_TEMPLATES.get(config.template, (None, None, None))
    if page.stage == "page" and identity_path and re.search(identity_path, urlsplit(page.url).path):
        page = replace(page, stage="detail")
    if config.template == "mudah":
        return product(page, config, profile, listing, identity_path, mudah_details, MUDAH_DETAIL_FIELDS,
                       listing_pagination=mudah_pagination)
    return product(page, config, profile, listing, identity_path)
