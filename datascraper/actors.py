"""Actor registry and built-in HTML extractors."""

import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from inspect import isasyncgenfunction, iscoroutinefunction, isgeneratorfunction, signature

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel

from . import __version__
from .actor_core import (
    CrawlInput,
    CssInput,
    Extraction,
    FieldSelector,
    Page,
    Selector,
    WebsiteInput,
    clean,
    link_url,
    links,
    meta,
    validate_selector,
)
from .images import FORMATS, ImageInput, collect_images
from .products import Product, ProductInput, product
from .source_actors import (
    JSON_TYPES,
    XML_TYPES,
    DiscoveryInput,
    JsonApiInput,
    MarketplaceInput,
    api_json,
    discover,
    marketplace,
)

__all__ = ["ACTORS", "Actor", "CrawlInput", "CssInput", "Extraction", "FieldSelector", "Page", "Product",
           "ProductInput", "Selector", "WebsiteInput", "clean", "css", "link_url", "links", "product",
           "validate_selector", "website"]

LOGGER = logging.getLogger(__name__)
ACTOR_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
MODULE_NAME = re.compile(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", re.ASCII)
MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")
DATASCRAPER_VERSION = Version(__version__)


class ActorModeError(ValueError):
    """Validated inputs select an execution mode the Actor does not support."""


class InvalidActor(ValueError):
    """An external Actor declaration does not meet the public contract."""


def website(page: Page, config: WebsiteInput) -> Extraction:
    soup = page.soup
    found = links(soup, page.url)
    record = page.provenance()
    if "title" in config.fields:
        record["title"] = clean(soup.title.get_text()) if soup.title else None
    if "description" in config.fields:
        record["description"] = meta(soup, "description") or meta(soup, "og:description")
    if "links" in config.fields:
        record["links"] = found
    if "images" in config.fields:
        record["images"] = links(soup, page.url, "img[src]", "src")
    if "text" in config.fields:
        main = soup.select_one("main, article") or soup.body or soup
        for tag in main.select("script, style, template, noscript, nav, footer"):
            tag.decompose()
        record["text"] = clean(main.get_text(" "))
    return Extraction([(record["canonical_url"] or page.url, record)], found)


def css(page: Page, config: CssInput) -> Extraction:
    records = []
    provenance = page.provenance()
    for item in page.soup.select(config.item_selector, limit=config.max_records + 1):
        fields = {}
        for name, rule in config.field_selectors.items():
            scope = page.soup if rule.scope == "page" else item
            target = scope.select_one(rule.selector)
            value = (target.get(rule.attribute) if rule.attribute else target.get_text(" ")) if target else None
            if isinstance(value, list):
                value = " ".join(value)
            fields[name] = clean(value) if isinstance(value, str) else None
        if any(value is not None for value in fields.values()):
            identity = json.dumps(fields, sort_keys=True, ensure_ascii=False)
            records.append((identity, fields | provenance))
    found = links(page.soup, page.url, config.pagination_selector) if config.pagination_selector else []
    return Extraction(records, found)


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    description: str
    model: type[CrawlInput]
    extract: Callable[[Page, CrawlInput], Extraction]
    sources: tuple[str, ...]
    output: type[BaseModel] | None = None
    modes: tuple[str, ...] = ("http",)
    media_types: tuple[str, ...] = ()
    verification: str = "tested"
    version: str = "1.0.0"
    requires_datascraper: str = ">=1.0.0,<2"

    def metadata(self) -> dict:
        return {
            "id": self.id, "name": self.name, "description": self.description, "version": self.version,
            "modes": self.modes, "sources": self.sources, "verification": self.verification,
            "origin": "built_in" if self.id in BUILTIN_ACTOR_IDS else "custom",
            "requires_datascraper": self.requires_datascraper,
        }

    def validate_input(self, values: dict) -> CrawlInput:
        config = self.model.model_validate(values)
        if config.mode not in self.modes:
            raise ActorModeError(f"This Actor supports these execution modes: {', '.join(self.modes)}")
        return config


ACTORS = {actor.id: actor for actor in (
    Actor("website", "Website Crawler", "Follow links within allowed domains and save selected page text, metadata or links.",
          WebsiteInput, website, ("HTML",)),
    Actor("product", "Product Scraper", "Collect catalogue and detail records using product metadata or HTML selectors.",
          ProductInput, product, ("HTML",), Product),
    Actor("css", "CSS Selector Scraper", "Turn repeating page elements into rows using named CSS fields and optional pagination.",
          CssInput, css, ("HTML",)),
    Actor("discovery", "Search and Discovery", "Find candidate URLs from known sources, search endpoints or optional SearXNG.",
          DiscoveryInput, discover, ("HTML", "XML", "JSON"), modes=("http",),
          media_types=("text/html", "application/xhtml+xml", *XML_TYPES, *JSON_TYPES)),
    Actor("images", "Image Collector", "Collect image URLs, alt text and license information, with optional file downloads.",
          ImageInput, collect_images, ("HTML", "Images"), media_types=("text/html", "application/xhtml+xml", *FORMATS)),
    Actor("json-api", "Authorized JSON API", "Collect JSON from authorized read-only GET or POST endpoints with field mapping and pagination.",
          JsonApiInput, api_json, ("JSON",), modes=("http",), media_types=JSON_TYPES),
    Actor("marketplace", "Marketplace Adapter Templates", "Configure marketplace listing and detail extraction. Mudah and Carousell templates require source verification.",
          MarketplaceInput, marketplace, ("HTML",), Product, verification="fixture_templates"),
)}
BUILTIN_ACTOR_IDS = frozenset(ACTORS)


def _text(value: object, maximum: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= maximum and bool(value.strip())


def _validate_registration(actor: object, registry: dict[str, Actor]) -> None:
    if not isinstance(actor, Actor):
        raise InvalidActor("expected an Actor instance")
    if not _text(actor.id, 30) or not ACTOR_ID.fullmatch(actor.id):
        raise InvalidActor("Actor ID must use lowercase letters, digits and single hyphens, up to 30 characters")
    if actor.id in BUILTIN_ACTOR_IDS or actor.id in registry:
        raise InvalidActor(f"duplicate Actor ID {actor.id}")
    if not _text(actor.name, 100) or not _text(actor.description, 1000) or not _text(actor.verification, 80):
        raise InvalidActor("provide a display name, description and verification label")
    if not isinstance(actor.sources, tuple) or not actor.sources or any(not _text(value, 80) for value in actor.sources):
        raise InvalidActor("sources must be a nonempty tuple of descriptions")
    if (not isinstance(actor.modes, tuple) or not actor.modes or any(mode not in ("http", "browser") for mode in actor.modes)
            or len(set(actor.modes)) != len(actor.modes)):
        raise InvalidActor("modes must be a tuple of distinct http or browser values")
    if actor.modes != ("http",):
        raise InvalidActor("This release supports HTTP Actor execution only")
    if not isinstance(actor.media_types, tuple) or any(
        not isinstance(value, str) or (value != "application/*+json" and not MEDIA_TYPE.fullmatch(value))
        for value in actor.media_types
    ):
        raise InvalidActor("media_types must be a tuple of lowercase MIME types")
    try:
        if not _text(actor.version, 80) or not _text(actor.requires_datascraper, 200):
            raise InvalidActor("provide an Actor version and DataScraper version range")
        Version(actor.version)
        supported = SpecifierSet(actor.requires_datascraper)
    except (InvalidVersion, InvalidSpecifier):
        raise InvalidActor("Actor version and DataScraper version range must follow PEP 440") from None
    if DATASCRAPER_VERSION not in supported:
        raise InvalidActor(f"incompatible with DataScraper {__version__}; install a compatible Actor version")
    if not isinstance(actor.model, type) or not issubclass(actor.model, CrawlInput):
        raise InvalidActor("input model must extend CrawlInput")
    if actor.output is not None and (not isinstance(actor.output, type) or not issubclass(actor.output, BaseModel)):
        raise InvalidActor("output schema must be a Pydantic model")
    try:
        schema = actor.model.model_json_schema()
        if actor.output is not None:
            actor.output.model_json_schema()
    except (Exception, SystemExit) as error:  # noqa: BLE001 - schema generation can call plugin code
        raise InvalidActor(f"JSON Schema generation failed ({type(error).__name__})") from None
    if schema.get("type") != "object" or not CrawlInput.model_fields.keys() <= schema.get("properties", {}).keys():
        raise InvalidActor("input JSON Schema must expose the shared CrawlInput fields")
    try:
        signature(actor.extract).bind(None, None)
    except (TypeError, ValueError):
        raise InvalidActor("extract must accept a Page and a validated input as positional arguments") from None
    for candidate in (actor.extract, type(actor.extract).__call__):
        if iscoroutinefunction(candidate) or isasyncgenfunction(candidate) or isgeneratorfunction(candidate):
            raise InvalidActor("extract must be a synchronous function that returns Extraction")


def load_local_actors(modules: str | None = None, *, registry: dict[str, Actor] | None = None) -> None:
    """Register modules explicitly selected by the operator, isolating rejected entries."""
    if registry is None:
        registry = ACTORS
    if modules is None:
        modules = os.environ.get("DATASCRAPER_ACTOR_MODULES", "")
    for name in dict.fromkeys(part.strip() for part in modules.split(",")):
        if not name:
            continue
        if not MODULE_NAME.fullmatch(name):
            LOGGER.warning("Ignored an invalid module name in DATASCRAPER_ACTOR_MODULES")
            continue
        try:
            declarations = getattr(import_module(name), "ACTORS", None)
        except (Exception, SystemExit) as error:  # noqa: BLE001 - isolate trusted module import failures
            LOGGER.warning("Could not load Actor module %s (%s). Check the module and its dependencies.",
                           name, type(error).__name__)
            continue
        if not isinstance(declarations, (list, tuple)):
            LOGGER.warning("Actor module %s must export ACTORS as a list or tuple", name)
            continue
        for position, actor in enumerate(declarations, 1):
            try:
                _validate_registration(actor, registry)
            except InvalidActor as error:
                LOGGER.warning("Ignored Actor module %s entry %d: %s", name, position, error)
            except (Exception, SystemExit) as error:  # noqa: BLE001 - isolate individual plugin declarations
                LOGGER.warning("Ignored Actor module %s entry %d: invalid declaration (%s)",
                               name, position, type(error).__name__)
            else:
                registry[actor.id] = actor
