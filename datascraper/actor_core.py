"""Actor input schemas and content extractors."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

import soupsieve
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from .network import DestinationDenied, canonical_host, normalize_url

Url = Annotated[str, Field(max_length=4096)]
Selector = Annotated[str, Field(min_length=1, max_length=500)]
MAX_CRAWL_REQUESTS = 500_000


class CrawlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_urls: list[Url] = Field(min_length=1, max_length=100)
    allowed_domains: list[str] = Field(default_factory=list, max_length=30)
    mode: Literal["http", "browser"] = "http"
    max_pages: int = Field(10, ge=1, le=MAX_CRAWL_REQUESTS)
    max_requests: int | None = Field(None, ge=1, le=MAX_CRAWL_REQUESTS)
    max_depth: int = Field(1, ge=0, le=20)
    max_records: int = Field(100, ge=1, le=100000)
    request_delay: float = Field(1, ge=0.2, le=60)
    concurrency: int = Field(1, ge=1, le=4)
    wait_for_selector: Selector | None = None
    browser_headless: bool = True
    scroll_steps: int = Field(0, ge=0, le=20)
    scroll_wait_ms: int = Field(400, ge=100, le=2000)
    browser_session: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    redact_contact_details: bool = False

    @field_validator("start_urls")
    @classmethod
    def validate_urls(cls, urls: list[str]) -> list[str]:
        return list(dict.fromkeys(normalize_url(url) for url in urls))

    @field_validator("allowed_domains")
    @classmethod
    def validate_domains(cls, domains: list[str]) -> list[str]:
        return list(dict.fromkeys(canonical_host(host.strip()) for host in domains))

    @field_validator("wait_for_selector")
    @classmethod
    def validate_wait_selector(cls, selector: str | None) -> str | None:
        return validate_selector(selector)

    @property
    def domains(self) -> frozenset[str]:
        return frozenset(self.allowed_domains or [urlsplit(url).hostname for url in self.start_urls])

    def seed_urls(self) -> list[str]:
        return self.start_urls

    @property
    def request_budget(self) -> int:
        return self.max_requests or self.max_pages


class WebsiteInput(CrawlInput):
    fields: list[Literal["title", "text", "description", "links", "images"]] = Field(
        default_factory=lambda: ["title", "text", "description", "links", "images"], max_length=5
    )


class FieldSelector(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selector: Selector
    attribute: str | None = Field(default=None, max_length=80, pattern=r"^[a-zA-Z_:][a-zA-Z0-9_:.\-]*$")
    scope: Literal["item", "page"] = "item"

    @field_validator("selector")
    @classmethod
    def valid_css(cls, selector: str) -> str:
        return validate_selector(selector)


class CssInput(CrawlInput):
    item_selector: Selector
    field_selectors: dict[Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")], FieldSelector] = Field(
        min_length=1, max_length=40
    )
    pagination_selector: Selector | None = None

    @field_validator("item_selector", "pagination_selector")
    @classmethod
    def valid_css(cls, selector: str | None) -> str | None:
        return validate_selector(selector)

    @field_validator("field_selectors")
    @classmethod
    def protect_provenance(cls, fields: dict) -> dict:
        if set(fields) & {"source_url", "canonical_url", "status", "collected_at"}:
            raise ValueError("Field name is reserved for source provenance")
        return fields


def validate_selector(selector: str | None) -> str | None:
    if selector is not None:
        try:
            soupsieve.compile(selector)
        except soupsieve.SelectorSyntaxError as exc:
            raise ValueError("Invalid CSS selector") from exc
    return selector


def clean(value: str, limit: int = 50000) -> str | None:
    return " ".join(value.split())[:limit] or None


EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_SEPARATORS = r"[ \t().-]*"
PHONE_NUMBER = re.compile(
    rf"(?<![\w+])(?:"
    rf"(?:\(?0|\(?(?:\+60|0060|60){PHONE_SEPARATORS}0?){PHONE_SEPARATORS}"
    rf"(?:1{PHONE_SEPARATORS}1(?:{PHONE_SEPARATORS}\d){{8}}"
    rf"|1{PHONE_SEPARATORS}[02-9](?:{PHONE_SEPARATORS}\d){{7}}"
    rf"|[3-9](?:{PHONE_SEPARATORS}\d){{7,8}})"
    rf"|\+\d(?:{PHONE_SEPARATORS}\d){{7,14}})(?![\w-])"
)
LOCAL_STREET = r"(?:jalan|jln\.?|lorong|lrg\.?|lebuh|persiaran|lengkok|laluan)"
ENGLISH_STREET = r"(?:road|street|avenue|lane|drive|court)"
HOUSE_NUMBER = r"(?:no\.?|nombor|number|lot|unit|#)"
UNIT_NUMBER = r"(?:[a-z][ -]?)?\d[\w/-]*"
ADDRESS_LABEL = r"(?:(?:pickup|pick-up|collection|delivery|home|street)\s+address|address|alamat(?:\s+pengambilan)?)"
LABELED_ADDRESS = re.compile(
    rf"\b{ADDRESS_LABEL}\s*[:=]\s*(?:(?:\b(?:no|jln|lrg)\.)|[^;.!?\r\n]){{1,250}}", re.IGNORECASE,
)
NUMBERED_STREET = re.compile(
    rf"(?<!\w)(?:{HOUSE_NUMBER}\s*)?{UNIT_NUMBER}\s*[, ]\s*"
    rf"(?:{LOCAL_STREET}\s+[^,;.!?\r\n]{{1,75}}|[\w' -]{{1,65}}\s+{ENGLISH_STREET}\b)"
    rf"|\b{LOCAL_STREET}\s+[^,;.!?\r\n]{{1,65}}?\s+{HOUSE_NUMBER}\s*{UNIT_NUMBER}\b",
    re.IGNORECASE,
)
PRECISE_LOCATION = re.compile(
    rf"(?:^\s*{LOCAL_STREET}\s+|\b(?:{HOUSE_NUMBER}|apartment|flat|blok|block|tingkat|level)\s*{UNIT_NUMBER}\b"
    rf"|^\s*{UNIT_NUMBER}\s+\S|\b{ENGLISH_STREET}\s*$)", re.IGNORECASE,
)
LOCATION_SEPARATOR = re.compile(r",\s*|\s+-\s+|[;\r\n]+")
POSTCODE = re.compile(r"^\s*\d{5}\s+(?=[a-z])", re.IGNORECASE)
LOCATION_ADDRESS_PREFIX = re.compile(rf"^\s*{ADDRESS_LABEL}\s*[:=]\s*", re.IGNORECASE)


def redact_contacts(record: dict) -> None:
    for key, value in record.items():
        if isinstance(value, str) and not key.endswith(("url", "_id", "image_path")):
            text = PHONE_NUMBER.sub("[phone redacted]", EMAIL_ADDRESS.sub("[email redacted]", value))
            if key in {"location", "original_location"}:
                parts = LOCATION_SEPARATOR.split(text)
                neighborhoods = [POSTCODE.sub("", LOCATION_ADDRESS_PREFIX.sub("", part.strip())) for part in parts]
                kept = [part for part in neighborhoods if part and not PRECISE_LOCATION.search(part)
                        and not NUMBERED_STREET.search(part) and "[phone redacted]" not in part
                        and "[email redacted]" not in part]
                if kept != parts:
                    text = ", ".join(kept) or None
            else:
                text = NUMBERED_STREET.sub("[address redacted]", LABELED_ADDRESS.sub("[address redacted]", text))
            record[key] = text


def link_url(base: str, reference: str) -> str | None:
    if not reference or reference.startswith("#"):
        return None
    try:
        return normalize_url(urljoin(base, reference.strip()))
    except DestinationDenied:
        return None


def links(soup: BeautifulSoup, base: str, selector: str = "a[href]", attribute: str = "href") -> list[str]:
    result = {}
    for tag in soup.select(selector, limit=1000):
        if isinstance(value := tag.get(attribute), str) and (url := link_url(base, value)):
            result[url] = None
    return list(result)


def meta(soup: BeautifulSoup, key: str) -> str | None:
    tag = soup.find("meta", attrs={"name": key}) or soup.find("meta", attrs={"property": key})
    value = tag.get("content") if tag else None
    return clean(value) if isinstance(value, str) else None


@dataclass(frozen=True)
class Page:
    soup: BeautifulSoup
    url: str
    status: int
    mime: str = "text/html"
    body: bytes | None = None
    stage: str = "page"
    candidate: dict | None = None

    def provenance(self) -> dict:
        tag = self.soup.select_one('link[rel~="canonical"][href]')
        canonical = link_url(self.url, tag["href"]) if tag else None
        if canonical and urlsplit(canonical).hostname != urlsplit(self.url).hostname:
            canonical = None
        return {
            "source_url": self.url, "canonical_url": canonical, "status": self.status,
            "collected_at": datetime.now(UTC).isoformat(),
        }


@dataclass(frozen=True)
class Extraction:
    records: list[tuple[str, dict[str, JsonValue]]]
    links: list[str]
    pagination: list[str] = field(default_factory=list)
    diagnostics: dict[str, int] = field(default_factory=dict)
    details: dict[str, dict | None] = field(default_factory=dict)


@dataclass(frozen=True)
class CrawlTarget:
    url: str
    depth: int
    stage: str = "page"
    candidate: dict | None = None
