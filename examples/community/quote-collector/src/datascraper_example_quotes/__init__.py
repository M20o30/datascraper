"""A trusted example Actor that works with the shared DataScraper crawler."""

import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from datascraper.actors import Actor, CrawlInput, Extraction, Page, Selector, clean, links, validate_selector


class QuoteInput(CrawlInput):
    mode: Literal["http"] = "http"
    quote_selector: Selector = Field(".quote", title="Quote item selector")
    text_selector: Selector = Field(".text", title="Quote text selector")
    author_selector: Selector = Field(".author", title="Author selector")
    next_selector: Selector | None = Field("li.next a[href]", title="Next page selector")

    @field_validator("quote_selector", "text_selector", "author_selector", "next_selector")
    @classmethod
    def valid_selector(cls, selector: str | None) -> str | None:
        return validate_selector(selector)


class QuoteRecord(BaseModel):
    quote: str
    author: str
    source_url: str
    canonical_url: str | None
    status: int
    collected_at: datetime


def extract_quotes(page: Page, config: QuoteInput) -> Extraction:
    provenance = page.provenance()
    records = []
    skipped = 0
    for item in page.soup.select(config.quote_selector, limit=min(config.max_records + 1, 1000)):
        text = item.select_one(config.text_selector)
        author = item.select_one(config.author_selector)
        quote = clean(text.get_text(" "), 2000) if text else None
        author_name = clean(author.get_text(" "), 200) if author else None
        if not quote or not author_name:
            skipped += 1
            continue
        identity = json.dumps([quote, author_name], ensure_ascii=False)
        records.append((identity, provenance | {"quote": quote, "author": author_name}))
    pagination = links(page.soup, page.url, config.next_selector) if config.next_selector else []
    return Extraction(records, [], pagination, {"quotes_skipped": skipped})


ACTORS = [Actor(
    id="community-quotes",
    name="Community Quote Collector",
    description="Collect quote and author pairs using CSS selectors and optional next-page links.",
    model=QuoteInput,
    extract=extract_quotes,
    sources=("HTML",),
    output=QuoteRecord,
    modes=("http",),
    verification="fixture_tested",
    version="1.0.0",
    requires_datascraper=">=1.0.0,<2",
)]
