"""Product extraction and reusable source profiles."""

import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from bs4 import Tag
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .actor_core import (
    MAX_CRAWL_REQUESTS,
    CrawlInput,
    Extraction,
    FieldSelector,
    Page,
    Selector,
    clean,
    link_url,
    links,
    meta,
    validate_selector,
)


class ProductImage(BaseModel):
    image_url: str
    source_url: str
    resolved_image_url: str | None = None
    local_image_path: str | None = None
    sha256: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    download_status: Literal["downloaded", "blocked", "failed", "not_in_backup"]
    download_error: str | None = None
    download_error_detail: str | None = None


class Product(BaseModel):
    source_url: str
    canonical_url: str | None = None
    source_website: str
    status: int
    collected_at: datetime
    schema_version: str = "1.2"
    source_id: str | None = None
    name: str = Field(min_length=1, max_length=1000)
    category: str | None = None
    subcategory: str | None = None
    description: str | None = None
    brand: str | None = None
    model: str | None = None
    price: str | None = None
    currency: str | None = None
    original_price: str | None = None
    original_currency: str | None = None
    condition: str | None = None
    original_condition: str | None = None
    condition_group: str = "unknown"
    original_category: str | None = None
    original_subcategory: str | None = None
    original_location: str | None = None
    availability: str | None = None
    location: str | None = None
    published_at: str | None = None
    original_published_at: str | None = None
    advertised_original_price: str | None = None
    original_advertised_original_price: str | None = None
    price_type: Literal["advertised_listing"] | None = None
    image_urls: list[str] = Field(default_factory=list)
    image_sources: dict[str, str] = Field(default_factory=dict)
    images: list[ProductImage] = Field(default_factory=list)
    listing_source_url: str | None = None
    detail_source_url: str | None = None
    detail_status: str | None = None
    detail_fields: list[str] = Field(default_factory=list)
    detail_missing_fields: list[str] = Field(default_factory=list)


ConditionGroup = Literal["new", "used", "refurbished", "unknown"]


ProductField = Literal[
    "name",
    "source_id",
    "product_url",
    "category",
    "subcategory",
    "description",
    "brand",
    "model",
    "price",
    "currency",
    "condition",
    "availability",
    "location",
    "image",
    "published_at",
    "advertised_original_price",
]


class ProductSelectors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_selector: Selector | None = None
    product_link_selector: Selector | None = None
    pagination_selector: Selector | None = None
    product_fields: dict[ProductField, FieldSelector] = Field(default_factory=dict)

    @field_validator("item_selector", "product_link_selector", "pagination_selector")
    @classmethod
    def valid_css(cls, selector: str | None) -> str | None:
        return validate_selector(selector)


class ProductInput(CrawlInput, ProductSelectors):
    adapter: Literal["auto", "generic", "books"] = "auto"
    collection_mode: Literal["listing_and_detail", "listing_only"] = "listing_and_detail"
    start_url_type: Literal["auto", "listing", "detail"] = "auto"
    listing_item_selector: Selector | None = None
    listing_fields: dict[ProductField, FieldSelector] = Field(default_factory=dict)
    detail_match_selector: Selector | None = None
    max_listing_requests: int | None = Field(None, ge=1, le=MAX_CRAWL_REQUESTS)
    max_detail_requests: int | None = Field(None, ge=1, le=MAX_CRAWL_REQUESTS)
    categories: list[str] = Field(default_factory=list, max_length=50)
    subcategories: list[str] = Field(default_factory=list, max_length=50)
    conditions: list[ConditionGroup] = Field(default_factory=list, max_length=4)
    location_contains: str = Field("", max_length=150)
    min_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    max_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    price_currency: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    category_map: dict[str, str] = Field(default_factory=dict, max_length=100)
    max_images_per_product: int = Field(10, ge=1, le=100)
    download_images: bool = False
    max_image_bytes: int = Field(2 * 1024 * 1024, ge=1024, le=5 * 1024 * 1024)
    max_image_storage_mib: int = Field(100, ge=1, le=4096)

    @field_validator("listing_item_selector", "detail_match_selector")
    @classmethod
    def valid_stage_selector(cls, selector: str | None) -> str | None:
        return validate_selector(selector)

    @model_validator(mode="after")
    def check_filters(self):
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("Minimum price must not exceed maximum price")
        return self


BOOKS = ProductSelectors(
    item_selector="article.product_page",
    product_link_selector=".product_pod h3 a[href]",
    pagination_selector="li.next a[href]",
    product_fields={
        "name": FieldSelector(selector=".product_main h1"),
        "source_id": FieldSelector(selector='th:-soup-contains("UPC") + td'),
        "category": FieldSelector(selector='th:-soup-contains("Product Type") + td'),
        "subcategory": FieldSelector(selector=".breadcrumb li:nth-last-child(2) a", scope="page"),
        "price": FieldSelector(selector=".product_main .price_color"),
        "description": FieldSelector(selector="#product_description + p"),
        "image": FieldSelector(selector="#product_gallery img", attribute="src"),
        "availability": FieldSelector(selector=".product_main .availability"),
    },
)

FIELD_MAP = {
    "source_id": ("sku", "productID", "gtin", "gtin13", "mpn"),
    "name": ("name",),
    "category": ("category",),
    "subcategory": ("subcategory",),
    "description": ("description",),
    "brand": ("brand", "manufacturer"),
    "model": ("model",),
    "price": ("price", "lowPrice"),
    "currency": ("priceCurrency",),
    "condition": ("itemCondition",),
    "availability": ("availability",),
    "product_url": ("url",),
    "location": ("availableAtOrFrom", "location"),
    "published_at": ("datePublished", "datePosted"),
    "advertised_original_price": ("originalPrice", "listPrice"),
}
SYMBOLS = {"£": "GBP", "€": "EUR", "RM": "MYR", "US$": "USD", "A$": "AUD", "C$": "CAD"}
CONDITIONS = {"NewCondition": "New", "UsedCondition": "Used", "RefurbishedCondition": "Refurbished",
              "DamagedCondition": "Damaged", "OpenBoxCondition": "Open box"}
AMOUNT = re.compile(r"(?<![\d.,+\-])\d+(?:[., ]\d+)*(?![\d.,])")
PRODUCT_PROPERTIES = {
    "brand": "brand", "jenama": "brand", "model": "model",
    "category": "category", "subcategory": "subcategory", "sub category": "subcategory",
    "location": "location", "lokasi": "location",
}


def scalar(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value") or value.get("@id")
    return clean(str(value)) if isinstance(value, (int, float, str)) and not isinstance(value, bool) else None


def normalize_price(original: str | None, currency: str | None) -> tuple[str | None, str | None]:
    code = currency.upper() if currency and re.fullmatch(r"[A-Za-z]{3}", currency) else SYMBOLS.get(currency)
    if not original:
        return None, code
    code = code or next((value for symbol, value in SYMBOLS.items() if symbol in original), None)
    if not code and (matched := re.search(r"\b([A-Z]{3})\b", original)):
        code = matched[1]
    amounts = AMOUNT.findall(original)
    if len(amounts) != 1 or re.search(r"[-−]\s*\d", original):
        return None, code
    amount = amounts[0].replace(" ", "")
    integer, separator, fraction = amount.rpartition("," if amount.rfind(",") > amount.rfind(".") else ".")
    if separator and 1 <= len(fraction) <= 2:
        amount = integer.replace(",", "").replace(".", "") + "." + fraction
    elif re.fullmatch(r"\d{1,3}(?:[,.]\d{3})+", amount):
        amount = amount.replace(",", "").replace(".", "")
    elif not amount.isdecimal():
        return None, code
    return amount, code


def type_is_product(value: object) -> bool:
    types = value if isinstance(value, list) else [value]
    return any(
        isinstance(kind, str) and kind.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1] == "Product"
        for kind in types
    )


def json_objects(value):
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def structured(page: Page, diagnostics: Counter):
    for script in page.soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except (ValueError, RecursionError):
            diagnostics["malformed_metadata"] += 1
            continue
        objects = list(json_objects(data))
        nodes = {node["@id"]: node for node in objects if isinstance(node.get("@id"), str) and len(node) > 1}
        list_item_urls = {id(node["item"]): scalar(node.get("url")) for node in objects
                          if node.get("@type") == "ListItem" and isinstance(node.get("item"), dict)}
        for item in objects:
            if not type_is_product(item.get("@type")):
                continue
            offers = item.get("offers")
            offer = (
                next((entry for entry in offers if isinstance(entry, dict)), {})
                if isinstance(offers, list)
                else offers
            )
            offer = offer if isinstance(offer, dict) else {}
            if isinstance(reference := offer.get("@id"), str):
                offer = nodes.get(reference, offer)
            details = item | {
                key: value
                for key, value in offer.items()
                if key
                in {
                    "price",
                    "lowPrice",
                    "priceCurrency",
                    "itemCondition",
                    "availability",
                    "availableAtOrFrom",
                    "datePublished",
                    "datePosted",
                    "originalPrice",
                    "listPrice",
                }
            }
            result = {
                key: next((text for name in names if (text := scalar(details.get(name)))), None)
                for key, names in FIELD_MAP.items()
            }
            properties = item.get("additionalProperty")
            for prop in properties if isinstance(properties, list) else [properties]:
                key = scalar(prop.get("name") or prop.get("propertyID")) if isinstance(prop, dict) else None
                if key and (field := PRODUCT_PROPERTIES.get(key.casefold().replace("-", " "))):
                    result[field] = result[field] or scalar(prop.get("value"))
            result["product_url"] = result["product_url"] or scalar(offer.get("url")) or list_item_urls.get(id(item))
            location = details.get("availableAtOrFrom") or details.get("location")
            if isinstance(location, dict):
                address = location.get("address", location)
                if isinstance(address, dict):
                    areas = [scalar(address.get(key)) for key in ("addressLocality", "addressRegion", "addressCountry")]
                    result["location"] = ", ".join(dict.fromkeys(area for area in areas if area)) or result["location"]
                elif isinstance(address, str):
                    result["location"] = scalar(address)
            result["image"] = item.get("image")
            yield result


def element_value(tag: Tag | None, attribute: str | None = None) -> str | None:
    if tag is None:
        return None
    if attribute:
        return scalar(tag.get(attribute))
    for name in ("content", "href", "src", "value", "datetime"):
        if value := scalar(tag.get(name)):
            return value
    return clean(tag.get_text(" "))


def microdata(page: Page):
    for item in page.soup.select("[itemscope][itemtype]"):
        if not type_is_product(item.get("itemtype", "").split()):
            continue
        result = {}
        for key, names in FIELD_MAP.items():
            result[key] = next(
                (
                    value
                    for name in names
                    if (value := element_value(item.select_one(f'[itemprop~="{name}"]')))
                ),
                None,
            )
        result["image"] = [element_value(tag) for tag in item.select('[itemprop~="image"]', limit=100)]
        yield result


def open_graph(page: Page):
    if (meta(page.soup, "og:type") or "").lower() not in {"product", "product.item"}:
        return
    fields = {
        "name": "og:title",
        "description": "og:description",
        "product_url": "og:url",
        "price": "product:price:amount",
        "currency": "product:price:currency",
        "availability": "product:availability",
        "brand": "product:brand",
        "condition": "product:condition",
        "source_id": "product:retailer_item_id",
    }
    result = {name: meta(page.soup, key) for name, key in fields.items()}
    result["image"] = [element_value(tag) for tag in page.soup.select('meta[property="og:image"]', limit=100)]
    yield result


def preferred_image(tag: Tag) -> list[str]:
    originals = [value for key in ("data-original", "data-full", "data-zoom-image")
                 if (value := scalar(tag.get(key)))]
    sized = []
    srcset = scalar(tag.get("srcset") or tag.get("data-srcset"))
    for part in (srcset or "").split(","):
        tokens = part.strip().split()
        if len(tokens) == 2 and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,3})?[wx]", tokens[1]):
            sized.append((float(tokens[1][:-1]), tokens[0]))
    if sized:
        originals.append(max(sized)[1])
    fallback = scalar(tag.get("data-src") or tag.get("src") or tag.get("href"))
    return (originals or ([fallback] if fallback else []))[:1]


def from_selectors(page: Page, selectors: ProductSelectors, limit: int):
    if not selectors.product_fields:
        return
    items = page.soup.select(selectors.item_selector, limit=limit) if selectors.item_selector else [page.soup]
    for item in items:
        values = {}
        for name, rule in selectors.product_fields.items():
            scope = page.soup if rule.scope == "page" else item
            matches = scope.select(rule.selector, limit=100 if name == "image" else 1)
            if name == "image":
                values[name] = [url for node in matches for url in (
                    [element_value(node, rule.attribute)] if rule.attribute else preferred_image(node)
                ) if url]
            else:
                node = next(iter(matches), None)
                values[name] = (
                    element_value(node, rule.attribute) if rule.attribute or name == "product_url"
                    else clean(node.get_text(" ")) if node is not None else None
                )
        if selectors.item_selector or any(values.values()):
            yield values


def condition_values(source: str | None) -> tuple[str | None, str]:
    if not source:
        return None, "unknown"
    label = source.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    label = CONDITIONS.get(label, label if label != source and label in {"New", "Used", "Refurbished"} else source)
    normalized = label.casefold()
    if re.search(r"refurbish|recondition|remanufactur", normalized):
        return label, "refurbished"
    if re.search(r"\b(?:used|pre[ -]?owned|preloved|second[ -]?hand|like new|open box)\b", normalized):
        return label, "used"
    if re.fullmatch(r"(?:brand[- ]?)?new(?:\b.*)?", normalized):
        return label, "new"
    return label, "unknown"


def publication_date(source: str | None) -> str | None:
    if source:
        try:
            return date.fromisoformat(source).isoformat() if len(source) == 10 else datetime.fromisoformat(source).isoformat()
        except ValueError:
            pass
    return None


def normalized_fields(page: Page, fields: dict, config: ProductInput, source_id_path: str | None) -> dict:
    provenance = page.provenance()
    host = urlsplit(page.url).hostname
    fields = fields.copy()
    reference = fields.pop("product_url", None)
    if reference and (url := link_url(page.url, reference)) and urlsplit(url).hostname == host:
        provenance["canonical_url"] = url
    if source_id_path and not fields.get("source_id"):
        path = urlsplit(provenance["canonical_url"] or page.url).path
        if found := re.search(source_id_path, path):
            fields["source_id"] = found[1]
    images = fields.pop("image", None)
    urls = []
    for image in images if isinstance(images, list) else [images]:
        if isinstance(image, dict):
            image = image.get("url") or image.get("contentUrl")
        if isinstance(image, str) and (url := link_url(page.url, image)):
            urls.append(url)
    mapping = {category.casefold().strip(): display for category, display in config.category_map.items()}
    for name in ("category", "subcategory", "location", "condition", "price", "currency",
                 "published_at", "advertised_original_price"):
        fields[f"original_{name}"] = fields.get(name)
    for name in ("category", "subcategory"):
        if value := fields.get(name):
            fields[name] = mapping.get(value.casefold(), value)
    fields["price"], fields["currency"] = normalize_price(fields["original_price"], fields["original_currency"])
    fields["advertised_original_price"], _ = normalize_price(fields["original_advertised_original_price"], None)
    fields["condition"], fields["condition_group"] = condition_values(fields["original_condition"])
    fields["published_at"] = publication_date(fields["original_published_at"])
    fields["price_type"] = "advertised_listing" if fields["original_price"] else None
    return provenance | fields | {
        "source_website": host, "image_urls": list(dict.fromkeys(urls)),
        "image_sources": dict.fromkeys(urls, page.url),
    }


def combine_product(primary: dict, fallback: dict, max_images: int) -> dict:
    combined = fallback | {key: value for key, value in primary.items() if value not in (None, [], "")}
    for name in ("price", "condition", "category", "subcategory", "published_at", "advertised_original_price"):
        raw = f"original_{name}"
        if primary.get(raw) is not None:
            combined[name] = primary.get(name)
            if name == "condition":
                combined["condition_group"] = primary["condition_group"]
    if not combined.get("original_condition"):
        combined["condition_group"] = "unknown"
    elif not primary.get("original_condition"):
        combined["condition_group"] = fallback.get("condition_group") or condition_values(fallback["original_condition"])[1]
    if (primary.get("price") and not primary.get("currency") and fallback.get("price")
            and primary["price"] != fallback["price"]):
        combined["currency"] = combined["original_currency"] = None
    combined["image_urls"] = list(dict.fromkeys(primary.get("image_urls", []) + fallback.get("image_urls", [])))[:max_images]
    sources = fallback.get("image_sources", {}) | primary.get("image_sources", {})
    combined["image_sources"] = {url: sources[url] for url in combined["image_urls"] if url in sources}
    if "detail_missing_fields" in primary:
        combined["detail_missing_fields"] = primary["detail_missing_fields"]
    return combined


def product_identity(record: dict) -> str:
    if record.get("source_id"):
        return f"{record['source_website']}#{record['source_id']}"
    if record.get("canonical_url") or record.get("detail_source_url"):
        return record.get("canonical_url") or record["detail_source_url"]
    stable = {key: record.get(key) for key in ("name", "category", "subcategory", "original_price", "image_urls")}
    return f"{record['source_url']}#{json.dumps(stable, ensure_ascii=False, sort_keys=True)}"


def matches_filters(record: dict, config: ProductInput) -> bool:
    category = (record.get("category") or "").casefold()
    subcategory = (record.get("subcategory") or "").casefold()
    if config.categories and not ({category, subcategory} & {item.strip().casefold() for item in config.categories}):
        return False
    if config.subcategories and subcategory not in {item.strip().casefold() for item in config.subcategories}:
        return False
    if config.conditions and record["condition_group"] not in config.conditions:
        return False
    if config.location_contains.strip().casefold() not in (record.get("location") or "").casefold():
        return False
    if config.price_currency and record.get("currency") != config.price_currency.upper():
        return False
    if config.min_price is None and config.max_price is None:
        return True
    if not record.get("price"):
        return False
    amount = Decimal(record["price"])
    return (config.min_price is None or amount >= Decimal(str(config.min_price))) and (
        config.max_price is None or amount <= Decimal(str(config.max_price))
    )


def accepted_product(fields: dict, config: ProductInput, diagnostics: dict) -> tuple[str, dict] | None:
    try:
        record = Product.model_validate(fields).model_dump(mode="json")
    except ValidationError:
        diagnostics["invalid_records"] = diagnostics.get("invalid_records", 0) + 1
        return None
    if not matches_filters(record, config):
        diagnostics["filtered_records"] = diagnostics.get("filtered_records", 0) + 1
        return None
    record["image_urls"] = record["image_urls"][:config.max_images_per_product]
    record["image_sources"] = {url: record["image_sources"][url] for url in record["image_urls"]
                               if url in record["image_sources"]}
    return product_identity(record), record


def product(page: Page, config: ProductInput, profile: ProductSelectors | None = None,
            listing: ProductSelectors | None = None, source_id_path: str | None = None,
            detail_extractor: Callable[[Page], dict] | None = None,
            detail_quality_fields: tuple[str, ...] = (),
            listing_pagination: Callable[[Page, Counter], list[str]] | None = None) -> Extraction:
    host = urlsplit(page.url).hostname
    if profile is None and (
        config.adapter == "books" or (config.adapter == "auto" and host == "books.toscrape.com")
    ):
        profile = BOOKS
        if config.collection_mode == "listing_only":
            listing = ProductSelectors(item_selector=".product_pod", product_fields={
                "name": FieldSelector(selector="h3 a"),
                "product_url": FieldSelector(selector="h3 a[href]"),
                "price": FieldSelector(selector=".price_color"),
                "image": FieldSelector(selector="img[src]"),
                "availability": FieldSelector(selector=".availability"),
            })
    selectors = profile or config
    detail_selector = config.product_link_selector or selectors.product_link_selector
    next_selector = config.pagination_selector or selectors.pagination_selector or '[rel~="next"][href]'
    diagnostics = Counter()
    bound = min(1000, max(config.max_records + 1, 100))
    structured_fields = list(structured(page, diagnostics))[:bound]
    microdata_fields = list(microdata(page))[:bound]
    product_links = links(page.soup, page.url, detail_selector) if detail_selector else []
    if config.listing_item_selector or config.listing_fields:
        listing = ProductSelectors(
            item_selector=config.listing_item_selector or (listing.item_selector if listing else None),
            product_fields=(listing.product_fields if listing else {}) | config.listing_fields,
        )
    match = config.detail_match_selector or (profile.item_selector if profile else None)
    cards = (list(from_selectors(page, listing, bound)) if listing else [])
    if listing is None and config.item_selector and (product_links or page.stage == "listing"):
        listing_rules = config.product_fields
        if detail_selector and "product_url" not in listing_rules:
            listing_rules = listing_rules | {"product_url": FieldSelector(selector=detail_selector)}
        cards = list(from_selectors(page, ProductSelectors(item_selector=config.item_selector,
                                                          product_fields=listing_rules), bound))
    schema_cards = [fields for fields in structured_fields + microdata_fields if fields.get("product_url")]
    page_urls = {page.url, page.provenance()["canonical_url"]} - {None}
    schema_urls = {link_url(page.url, fields["product_url"]) for fields in schema_cards} - {None}
    is_detail = page.stage == "detail" or (page.stage != "listing" and (
        bool(match and page.soup.select_one(match)) or bool(page_urls & schema_urls)
    ))
    is_listing = not is_detail and (
        page.stage == "listing" or product_links or cards or len(schema_urls) > 1
    )
    pagination = links(page.soup, page.url, next_selector) if not is_detail else []
    records = []
    if is_listing:
        diagnostics["listing_pages"] = 1
        if listing_pagination and not config.pagination_selector:
            if not pagination and (product_links or cards or schema_cards):
                pagination = listing_pagination(page, diagnostics)
            if pagination:
                diagnostics["listing_pages_with_next"] = 1
        details = {url: {"listing_source_url": page.url, "canonical_url": url, "detail_status": "not_requested"}
                   for url in product_links}
        for fields in schema_cards[:bound] + cards:
            href = link_url(page.url, fields["product_url"]) if fields.get("product_url") else None
            candidate = normalized_fields(page, fields, config, source_id_path)
            candidate.update(listing_source_url=page.url, canonical_url=href, detail_status="not_requested")
            if href:
                candidate.update(source_url=href, source_website=urlsplit(href).hostname)
            if href and href != page.url and config.collection_mode == "listing_and_detail":
                if previous := details.get(href):
                    candidate = combine_product(candidate, previous, config.max_images_per_product)
                details[href] = candidate
            elif accepted := accepted_product(candidate, config, diagnostics):
                records.append(accepted)
        if config.collection_mode == "listing_only":
            details.clear()
        if not records and not details:
            diagnostics["pages_without_products"] += 1
        return Extraction(records, [], pagination, dict(diagnostics), details)

    if config.collection_mode == "listing_only":
        return Extraction([], [], pagination, {"pages_without_products": 1})
    strategies = [structured_fields, microdata_fields, open_graph(page)]
    if config.product_fields:
        strategies.insert(0, from_selectors(page, config, bound))
    if profile and (is_detail or not match):
        strategies.append(from_selectors(page, profile, bound))
    if is_detail:
        diagnostics["detail_pages"] = 1
        fields = {}
        if detail_extractor:
            strategies.insert(int(bool(config.product_fields)), [detail_extractor(page)])
        references = page_urls | {(page.candidate or {}).get("canonical_url")} - {None}
        for strategy in strategies:
            candidates = list(strategy)
            matched = next((value for value in candidates if value.get("product_url")
                            and link_url(page.url, value["product_url"]) in references), None)
            if matched is None and len(candidates) == 1 and not candidates[0].get("product_url"):
                matched = candidates[0]
            if matched:
                earlier = fields.get("image")
                fields = {key: value for key, value in matched.items() if value} | fields
                if earlier and (later := matched.get("image")):
                    fields["image"] = ((earlier if isinstance(earlier, list) else [earlier])
                                       + (later if isinstance(later, list) else [later]))
                if not publication_date(fields.get("published_at")) and publication_date(matched.get("published_at")):
                    fields["published_at"] = matched["published_at"]
        if fields:
            detail = normalized_fields(page, fields, config, source_id_path)
            found_fields = sorted(key for key in fields if detail.get("image_urls" if key == "image" else key))
            missing_fields = [key for key in detail_quality_fields if not detail.get(key)]
            detail.update(detail_source_url=page.url, detail_status="partial" if missing_fields else "enriched",
                          detail_fields=found_fields, detail_missing_fields=missing_fields)
            detail["canonical_url"] = detail.get("canonical_url") or page.url
            if page.candidate:
                detail = combine_product(detail, page.candidate, config.max_images_per_product)
            if accepted := accepted_product(detail, config, diagnostics):
                records.append(accepted)
                diagnostics["details_extracted"] = 1
                if detail_quality_fields:
                    diagnostics["details_partial" if missing_fields else "details_complete"] = 1
                    diagnostics.update(f"detail_field_{key}" for key in detail_quality_fields if key not in missing_fields)
                    diagnostics["detail_field_image"] = int("image" in found_fields)
                    diagnostics["detail_unparsed_publication_date"] = int(
                        "published_at" in missing_fields and bool(fields.get("published_at"))
                    )
            elif diagnostics["filtered_records"] == 0:
                diagnostics["detail_extraction_failures"] = 1
        else:
            diagnostics["detail_extraction_failures"] = 1
            if page.candidate and page.candidate.get("name"):
                fallback = page.candidate | {"detail_status": "missing_product", "detail_source_url": page.url}
                if accepted := accepted_product(fallback, config, diagnostics):
                    records.append(accepted)
        follow = []
    else:
        for candidates in strategies:
            for fields in candidates:
                if not any(fields.values()):
                    diagnostics["invalid_records"] += 1
                    continue
                detail = normalized_fields(page, fields, config, source_id_path)
                if not config.item_selector:
                    detail.update(detail_source_url=page.url, detail_status="enriched",
                                  detail_fields=sorted(key for key, value in fields.items() if value))
                if accepted := accepted_product(detail, config, diagnostics):
                    records.append(accepted)
            if records:
                break
        if records:
            diagnostics.update(detail_pages=1, details_extracted=1)
        follow = [] if profile or detail_selector else links(page.soup, page.url)
    if not records and not any(diagnostics[key] for key in ("invalid_records", "filtered_records")):
        diagnostics["pages_without_products"] += 1
    return Extraction(records, follow, pagination, dict(diagnostics))
