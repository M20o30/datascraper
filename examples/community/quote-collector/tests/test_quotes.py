from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from datascraper_example_quotes import ACTORS, QuoteInput, QuoteRecord
from pydantic import ValidationError

from datascraper.actors import Page

FIXTURE = Path(__file__).with_name("fixtures") / "quotes.html"


def test_extracts_quote_provenance_and_pagination():
    url = "https://example.org/quotes/"
    page = Page(BeautifulSoup(FIXTURE.read_bytes(), "lxml"), url, 200)
    actor, = ACTORS
    extraction = actor.extract(page, actor.validate_input({"start_urls": [url]}))
    (identity, record), = extraction.records
    validated = QuoteRecord.model_validate(record)
    assert (validated.quote, validated.author, validated.source_url) == ("Learn by making.", "Ada", url)
    assert identity == '["Learn by making.", "Ada"]'
    assert extraction.pagination == ["https://example.org/page/2/"]
    assert extraction.diagnostics == {"quotes_skipped": 1}


def test_invalid_selector_rejected_by_package_schema():
    with pytest.raises(ValidationError, match="Invalid CSS selector"):
        QuoteInput(start_urls=["https://example.org/quotes/"], text_selector="[")
