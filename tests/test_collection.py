import asyncio
import base64
import csv
import io
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import closing, suppress
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile
from zlib import crc32

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from datascraper.api import create_app
from datascraper.network import (
    DestinationDenied,
    DestinationPolicy,
    UpstreamProxy,
    normalize_url,
    public_address,
)
from datascraper.source_actors import MarketplaceInput

MARKET_CATALOG = "/malaysia/furniture-and-decoration-for-sale"
PRIVATE_NUMBER = "012-345 6789"
PRIVATE_EMAIL = "seller@example.org"
PRIVATE_ADDRESS = "No. 17, Jalan Contoh 3"


def marketplace_card(path, title, condition="Used - Good", photo=""):
    return (f'<article data-mudah-card><a data-mudah-link href="{path}"><h2 data-mudah-title>{title}</h2></a>'
            f'<span data-mudah-price>RM 75.00</span><span data-mudah-condition>{condition}</span>'
            f'<span data-mudah-category>Home &amp; Living</span>{photo}</article>')


def mudah_pager(current, final=3):
    buttons = [f'<li><button {"aria-current=page disabled" if page == current else ""}>{page}</button></li>'
               for page in range(1, final + 1)]
    return ('<nav aria-label="Pagination"><ul><li>Previous</li>' + "".join(buttons)
            + f'<li><button {"disabled" if current == final else ""}>Next</button></li></ul></nav>')


@pytest.fixture(scope="module")
def source():
    hold = Event()
    visited = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/api-search" or self.headers.get("Content-Type") != "application/json":
                self.send_error(400)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body = json.dumps({"results": [{"sku": "authorized", "name": payload["search"]}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            visited.append(self.path)
            self.send_source()

        def send_source(self):
            parsed = urlsplit(self.path)
            pages = {
                "/": '<title>Shop</title><main>Demo <a href="/product#fragment">Product</a></main>',
                "/product": '<title>Product</title><script type="application/ld+json">' + json.dumps({
                    "@context": "https://schema.org", "@type": "Product", "name": "Desk", "sku": "fixture-1",
                    "offers": {"price": "32.00", "priceCurrency": "myr"}, "image": ["/photo.png"],
                }) + "</script>",
                "/css": '<section><b>=formula</b></section><a class="next" href="/css2">Next</a>',
                "/css2": '<section><b>=formula</b></section><section><b>Other</b></section>',
                "/phase-b/quotes": '<title>Quotes fixture</title><main><div class="quote">'
                                   '<span class="text">First quote</span><small class="author">Alex</small></div>'
                                   '<ul><li class="next"><a href="/phase-b/quotes/2">Next</a></li></ul></main>',
                "/phase-b/quotes/2": '<title>Next page</title><main><div class="quote">'
                                     '<span class="text">Second quote</span><small class="author">Sam</small></div></main>',
                "/js": '<title>JS</title><main></main><script>setTimeout(() => { '
                       'document.querySelector("main").innerHTML = "<h1>Rendered fixture</h1>"; }, 250);</script>',
                "/restart": '<title>Start</title><a href="/hold">Continue</a>',
                "/restart-assets": '<a href="/restart-a-93001.htm">First</a><a href="/restart-b-93002.htm">Second</a>',
                "/restart-a-93001.htm": '<article data-mudah-detail><h1 data-mudah-title>First</h1>'
                                         '<img data-mudah-photo src="/photo.png"></article>',
                "/restart-b-93002.htm": '<article data-mudah-detail><h1 data-mudah-title>Second</h1>'
                                         '<img data-mudah-photo src="/copy.png"><img data-mudah-photo src="/asset-wait.png">'
                                         '</article>',
                "/hold": '<title>Hold</title>',
                "/without-product": '<title>Unrelated page</title><p>General information</p>',
                "/scroll": '<title>Scroll</title><div style="height:2500px"></div><main></main>'
                           '<script>addEventListener("scroll", () => { if (scrollY > 100) '
                           'document.querySelector("main").innerHTML = "<h1>Loaded by scrolling</h1>"; });</script>',
                "/unstable": '<title>Recovered after retry</title>',
                "/throttle": '<title>Recovered after rate limit</title>',
                "/timeout": '<title>Recovered after timeout</title>',
                "/contact": '<main>Contact example@example.org or +60 12 345 6789.</main>',
                "/invalid-product": '<script type="application/ld+json">{"@type":"Product","sku":"missing-name"}</script>',
                "/catalog-empty": '<a href="/without-product">Another page</a>',
                "/image-page": '<link rel="license" href="/license">'
                               '<img src="/photo.png"><img data-src="/copy.png" src="/placeholder">'
                               '<img src="/forged.png"><img src="/never-fetch.png">',
                "/market": '<div data-mudah-listing><a href="/market-detail">Desk</a></div>',
                "/market-detail": '<article data-mudah-detail><h1 data-mudah-title>Fixture desk</h1>'
                                 '<span data-mudah-id>MD-1</span><p data-mudah-price>RM 32.50</p>'
                                 '<p data-mudah-condition>Used - Good</p></article>',
                "/privacy-fallback": marketplace_card(
                    "/absent-92301.htm", f"Used desk {PRIVATE_NUMBER}", photo='<img data-mudah-photo src="/photo.png">',
                ).replace("</article>", f'<p data-mudah-description>Solid oak. Address: {PRIVATE_ADDRESS}, '
                          f'Skudai. Email {PRIVATE_EMAIL}.</p><p data-mudah-location>{PRIVATE_ADDRESS}, '
                          '81300 Skudai, Johor</p></article>'),
                "/absent-92301.htm": '<h1>Unavailable</h1>',
                "/description-tab-92401.htm": '<main><h1>Desk</h1><p>List-ID: 92401</p>'
                    '<button id="description" aria-controls="seller-note">Description</button>'
                    '<div id="seller-note"><p>Solid oak. Minor scratches.</p><button>Read more</button></div>'
                    '<div><span>Location</span><span>Johor - Skudai</span></div></main>',
                "/description-state-92402.htm": '<main><h1>Chair</h1><p>List-ID: 92402</p></main>'
                    '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {
                        "related": {"ad_id": 99999, "description": "Unrelated product"},
                        "ad": {"list_id": 92402, "adDescription": f"<p>Wooden chair.</p><p>Call {PRIVATE_NUMBER}.</p>"},
                    }}}) + '</script>',
                "/description-meta-92403.htm": '<meta property="og:type" content="website">'
                    '<meta property="og:url" content="/description-meta-92403.htm">'
                    '<meta property="og:description" content="Solid study chair with spare seat.">'
                    '<main><h1>Study chair</h1><p>List-ID: 92403</p></main>',
                "/description-absent-92404.htm": '<main><h1>Bookcase</h1><p>List-ID: 92404</p>'
                    '<button> Description </button><div data-testid="description-preview">—</div>'
                    '<h4>Mudah Safety Tip</h4><p>Unrelated safety information.</p></main>'
                    '<meta property="og:url" content="/unrelated"><meta property="og:description" content="Unrelated">',
                "/mudah-semantic": '<a href="/semantic-chair-91001.htm">Chair</a><a href="/semantic-desk-91002.htm">Desk</a>'
                                   '<a href="http://cdn.fixture.test/not-a-document-91003.htm">Untrusted document target</a>',
                "/semantic-chair-91001.htm": '<nav aria-label="Breadcrumb"><a href="/">Home</a><a href="/johor">Johor</a>'
                    '<a href="/johor/furniture-for-sale">Furniture</a><a href="/johor/chairs-for-sale">Chairs</a><span>Chair</span></nav>'
                    '<main><h1>Chair</h1><p>List-ID: 91001 <time datetime="2026-11-25T09:30:00+08:00">Today 09:30</time></p>'
                    '<div aria-roledescription="carousel"><img alt="Chair - photo 1 of 4" src="/placeholder" '
                    'srcset="/thumbnail 100w, http://cdn.fixture.test/photo.png 800w">'
                    '<img alt="Chair - photo 2 of 4" src="http://img.fixture.test/copy.png">'
                    '<img alt="Chair - photo 3 of 4" src="http://cdn.fixture.test/image-blocked-redirect">'
                    '<img alt="Chair - photo 4 of 4" src="http://cdn.fixture.test/fixture-cross-redirect"></div>'
                    '<h2>Description</h2><h2>Specification</h2><div><p>Oak chair.</p><p>Seat has minor wear.</p></div>'
                    '<h4>Mudah Safety Tip</h4><p>Safety copy stays outside the description.</p>'
                    '<div><span>Location</span><a href="/johor">Johor - Skudai</a></div><dl><dt>Brand</dt><dd>Fixture Co</dd></dl>'
                    '<img alt="Advertiser profile" src="/seller.png"></main>'
                    '<script type="application/ld+json">' + json.dumps({
                        "@type": "Product", "name": "Chair", "offers": {"price": "75", "priceCurrency": "MYR"},
                        "additionalProperty": [{"@type": "PropertyValue", "name": "Model", "value": "Chair II"}],
                    }) + '</script>',
                "/semantic-desk-91002.htm": '<main><h1>Desk</h1><p>List-ID: 91002 Today 10:15</p>'
                    '<img alt="Desk - photo 1 of 1" src="http://cdn.fixture.test/photo.png"></main>'
                    '<script type="application/ld+json">{"@type":"Product","name":"Desk","offers":{"price":90,"priceCurrency":"MYR"}}</script>',
                "/market-v2": marketplace_card("/desk-90101.htm", "Oak desk preview", photo='<img data-mudah-photo src="/photo.png">')
                              + marketplace_card("/blocked-90102.htm", "Blocked chair", "Brand new")
                              + marketplace_card("/plain-90103.htm", "Plain chair", "Unstated")
                              + '<a data-mudah-next href="/market-v2-next">Next</a>',
                "/market-v2-next": marketplace_card("/desk-alias-90101.htm", "Desk duplicate")
                                   + marketplace_card("/refurb-90104.htm", "Refurbished lamp", "Refurbished"),
                "/desk-90101.htm": '<article data-mudah-detail><h1 data-mudah-title>Oak study desk</h1>'
                                   '<div data-mudah-description>Solid oak desk. <b>One small scratch.</b></div>'
                                   '<span data-mudah-brand>DeskCo</span><span data-mudah-model>Study 2</span>'
                                   '<span data-mudah-location>Skudai, Johor</span><span data-mudah-subcategory>Desks</span>'
                                   '<span data-mudah-original-price>RM 100.00</span><span data-mudah-availability>In stock</span>'
                                   '<time data-mudah-published datetime="2026-11-20"></time>'
                                   '<img data-mudah-photo src="/thumbnail.png" data-original="/copy.png">'
                                   '<img data-mudah-photo src="/thumbnail.png" srcset="/thumbnail.png 100w, /redirect-photo 400w">'
                                   '<img data-mudah-photo src="/image-blocked-redirect"></article>',
                "/desk-alias-90101.htm": '<article data-mudah-detail><span data-mudah-brand>DeskCo</span></article>',
                "/plain-90103.htm": '<p>Product detail data unavailable</p>',
                "/refurb-90104.htm": '<article data-mudah-detail><p data-mudah-description>Repaired switch.</p></article>',
                "/market-images": '<article data-mudah-detail><h1 data-mudah-title>Image limits desk</h1>'
                                  '<img data-mudah-photo src="/asset-large-a.png"><img data-mudah-photo src="/asset-large-b.png">'
                                  '<img data-mudah-photo src="/asset-large-copy.png"></article>',
                "/market-scroll": '<div style="height:2400px"></div><section></section>'
                                  '<script>addEventListener("scroll", () => {document.querySelector("section").innerHTML = '
                                  + json.dumps(marketplace_card("/desk-90101.htm", "Scrolled desk")) + '})</script>',
                "/carousell": '<div data-carousell-listing><a href="/carousell-detail">Chair</a></div>',
                "/carousell-detail": '<article data-carousell-detail><h1 data-carousell-title>Fixture chair</h1>'
                                    '<span data-carousell-id>C-1</span><p data-carousell-price>RM 21.25</p>'
                                    '<p data-carousell-condition>https://schema.org/UsedCondition</p></article>',
                "/carousell-v2": '<a href="/p/camera-42212/">Camera</a><a data-carousell-next href="/carousell-v2-next">Next</a>'
                                 '<script type="application/ld+json">' + json.dumps({
                                     "@type": "ItemList", "itemListElement": [{
                                         "@type": "ListItem", "url": "/p/camera-42212/", "item": {
                                             "@type": "Product", "name": "Pocket camera",
                                             "offers": {"price": "149", "priceCurrency": "MYR", "itemCondition": "Like new"},
                                         },
                                     }],
                                 }) + "</script>",
                "/carousell-v2-next": '<a href="/p/camera-42212/#related">Repeated camera</a>',
                "/p/camera-42212/": '<script type="application/ld+json">' + json.dumps({"@graph": [{
                    "@type": "Product", "url": "/p/camera-42212/", "model": "Pocket II",
                    "brand": {"name": "Fixture Camera Co"}, "description": "Compact camera with box.",
                    "image": {"contentUrl": "/photo.png"}, "datePublished": "2026-11-20T08:00:00+08:00",
                    "offers": {"availableAtOrFrom": {"address": {"addressLocality": "Skudai", "addressRegion": "Johor"}}},
                }, {"@type": "Product", "url": "/p/related-42213/", "name": "Unrelated"}]}) + "</script>",
                "/microdata": '<article itemscope itemtype="https://schema.org/Product">'
                              '<h1 itemprop="name">Microdata desk</h1><img itemprop="image" src="/desk.jpg">'
                              '<span itemprop="offers" itemscope itemtype="https://schema.org/Offer">'
                              '<meta itemprop="price" content="1.234,56"><meta itemprop="priceCurrency" content="eur">'
                              '</span></article>',
            }
            if parsed.path == MARKET_CATALOG:
                query = parse_qs(parsed.query)
                mode = query.get("q", [""])[0]
                number = int(query.get("o", ["1"])[0])
                if mode == "repeat":
                    number = 1
                if mode == "oak desk" and query.get("price") == ["10-120"]:
                    ids = {1: range(1, 46), 2: range(45, 59), 3: range(59, 62)}.get(number, [])
                elif mode in {"limits", "repeat"}:
                    ids = {1: range(101, 103), 2: range(103, 105), 3: range(105, 107)}.get(number, [])
                else:
                    ids = []
                pages[self.path] = "".join(f'<a href="/catalog-product-{92000 + item}.htm">Product {item}</a>'
                                           for item in ids) + mudah_pager(number)
            if parsed.path.startswith("/catalog-product-"):
                identity = int(parsed.path.removeprefix("/catalog-product-").removesuffix(".htm"))
                if identity == 92007:
                    pages[self.path] = "<main><h1>Product no longer available</h1></main>"
                else:
                    payload = {"@type": "Product", "name": f"Product {identity}", "sku": str(identity),
                               "offers": {"price": 75, "priceCurrency": "MYR",
                                          "itemCondition": "New" if identity < 92007 else "Second-hand (Used)"}}
                    pages[self.path] = '<script type="application/ld+json">' + json.dumps(payload) + '</script>'
            if self.path.startswith("/books/"):
                section = self.path.removeprefix("/books/")
                if section.startswith("page-"):
                    index = int(section.removeprefix("page-"))
                    cards = [f'<article class="product_pod"><h3><a href="book-{i}">Book {i}</a></h3></article>'
                             for i in range(20 * index, 20 * (index + 1))]
                    next_page = f'<li class="next"><a href="page-{index + 1}">Next</a></li>' if index < 2 else ''
                    pages[self.path] = '<a href="/without-product">Unrelated nav</a>' + ''.join(cards) + next_page
                else:
                    index = int(section.removeprefix("book-"))
                    pages[self.path] = '<ul class="breadcrumb"><li><a>Poetry</a></li><li>Book</li></ul>' + (
                        f'<article class="product_page"><div class="product_main"><h1>Book {index}</h1>'
                        '<p class="price_color">£12.35</p><p class="availability">In stock</p></div>'
                        f'<div id="product_description"></div><p>Description {index}</p>'
                        f'<div id="product_gallery"><img src="/covers/{index}.jpg"></div>'
                        f'<table><tr><th>UPC</th><td>book-{index}</td></tr><tr><th>Product Type</th><td>Books</td></tr>'
                        '</table></article><article class="product_pod"><h3><a href="/without-product">Related</a>'
                        '</h3></article>')
            if self.path in {"/hold", "/asset-wait.png"}:
                hold.wait(20)
            if self.path == "/timeout" and visited.count(self.path) == 1:
                time.sleep(2.5)
            if self.path == "/fixture-cross-redirect":
                self.send_response(302)
                self.send_header("Location", "http://unapproved.fixture.test/photo.png")
                self.end_headers()
                return
            if self.path in {"/redirect-photo", "/image-blocked-redirect"}:
                self.send_response(302)
                self.send_header("Location", "/photo.png" if self.path == "/redirect-photo" else "/never-fetch.png")
                self.end_headers()
                return
            if self.path in {"/unstable", "/throttle"} and visited.count(self.path) == 1:
                self.send_response(503 if self.path == "/unstable" else 429)
                self.send_header("Retry-After", "1")
                self.end_headers()
                return
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/unauthorized")
                self.end_headers()
                return
            if self.path in {"/forbidden", "/blocked-90102.htm"}:
                self.send_response(403)
                self.end_headers()
                return
            if self.path == "/unauthorized":
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/robots.txt":
                body, content_type = "User-agent: *\nDisallow: /forbidden-by-robots\nDisallow: /never-fetch.png\n", "text/plain"
            elif self.path == "/posts/1":
                body, content_type = '{"id": 1, "userId": 7, "title": "Fixture post"}', "application/json"
            elif self.path == "/phase-b/invalid.json":
                body, content_type = "[false]", "application/json"
            elif parsed.path == "/api-fixture":
                page_index = parse_qs(parsed.query).get("p", ["1"])[0]
                values = {"1": [1, 2], "2": [2, 3]}.get(page_index, [])
                body = json.dumps({"items": [{"id": value, "details": {"name": f"Item {value}"}} for value in values]})
                content_type = "application/json"
            elif parsed.path == "/searx-fixture":
                params = parse_qs(parsed.query)
                if params.get("q") != ["oak furniture"] or params.get("format") != ["json"]:
                    self.send_error(400)
                    return
                results = {"1": ["/desk-90101.htm#share", "/unrelated", "https://other.example/item.htm"],
                           "2": ["/desk-90101.htm", "/refurb-90104.htm"]}.get(params["pageno"][0], [])
                body = json.dumps({"results": [{"url": ref, "title": "Fixture result"} for ref in results]})
                content_type = "application/json"
            elif self.path == "/conditional" and self.headers.get("If-None-Match") == '"fixture-v1"':
                self.send_response(304)
                self.end_headers()
                return
            elif self.path == "/sitemap.xml":
                body = '<sitemapindex><sitemap><loc>/products.xml</loc></sitemap></sitemapindex>'
                content_type = "application/xml"
            elif self.path == "/products.xml":
                body = '<urlset><url><loc>/product#ref</loc></url><url><loc>/product</loc></url></urlset>'
                content_type = "application/xml"
            elif self.path == "/feed.xml":
                body = '<rss><channel><item><title>Chair listing</title><link>/carousell-detail</link></item></channel></rss>'
                content_type = "application/rss+xml"
            elif self.path.startswith("/asset-large-") or self.path in {"/photo.png", "/copy.png", "/asset-wait.png"}:
                body = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aQ1sAAAAASUVORK5CYII=")
                if self.path.startswith("/asset-large-"):
                    fill = b"b" if self.path == "/asset-large-b.png" else b"a"
                    payload = b"tEXtTest\0" + fill * 600_000
                    body = body[:-12] + (len(payload) - 4).to_bytes(4, "big") + payload + crc32(payload).to_bytes(4, "big") + body[-12:]
                content_type = "image/png"
            elif self.path == "/forged.png":
                body, content_type = "ordinary text", "image/png"
            elif self.path == "/large":
                body, content_type = "x" * (6 * 1024 * 1024), "text/html"
            elif self.path in pages:
                body, content_type = pages[self.path], "text/html; charset=utf-8"
            else:
                self.send_response(404)
                self.end_headers()
                return
            data = body.encode() if isinstance(body, str) else body
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            with suppress(OSError):
                self.wfile.write(data)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", ("http", "127.0.0.1", server.server_port), visited, hold
        finally:
            hold.set()
            server.shutdown()
            thread.join(5)


@pytest.fixture
def client(tmp_path, source):
    with TestClient(create_app(tmp_path, fixture_origin=source[1]), base_url="http://localhost") as client:
        yield client


def create_job(client, source, path, actor="website", **settings):
    response = client.post("/api/jobs", json={"actor_id": actor, "input": {
        "start_urls": [source[0] + path], "request_delay": 0.2, **settings,
    }})
    assert response.status_code == 202, response.text
    return response.json()["id"]


def poll(client, job_id, until=None):
    if until is None:
        until = lambda job: job["status"] not in {"QUEUED", "RUNNING"}
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        response.raise_for_status()
        job = response.json()
        if until(job):
            return job
        time.sleep(0.1)
    pytest.fail(f"Job did not reach the expected state: {job}")


def records(client, job):
    response = client.get(f"/api/datasets/{job['dataset_id']}/records")
    response.raise_for_status()
    return response.json()


def test_website_product_and_exports(client, source):
    assert client.get("/api/health").json()["status"] == "ok"
    website = poll(client, create_job(client, source, "/"))
    assert website["status"] == "COMPLETED", website
    assert [page["title"] for page in records(client, website)] == ["Shop", "Product"]
    product = poll(client, create_job(client, source, "/", actor="product"))
    assert product["status"] == "COMPLETED", product
    [item] = records(client, product)
    assert (item["source_id"], item["name"], item["price"], item["currency"]) == ("fixture-1", "Desk", "32.00", "MYR")
    base = f"/api/datasets/{product['dataset_id']}/export"
    assert client.get(base + "/json").json() == [item]
    assert json.loads(client.get(base + "/jsonl").text) == item
    assert next(csv.DictReader(io.StringIO(client.get(base + "/csv").text)))["price"] == "32.00"


def test_selector_pagination_dedup_and_csv(client, source):
    job = poll(client, create_job(client, source, "/css", actor="css", item_selector="section",
                                 field_selectors={"title": {"selector": "b"}}, pagination_selector=".next"))
    assert job["status"] == "COMPLETED", job
    assert job["metrics"]["duplicate_records"] == 1
    assert [record["title"] for record in records(client, job)] == ["=formula", "Other"]
    content = client.get(f"/api/datasets/{job['dataset_id']}/export/csv").text
    assert next(csv.DictReader(io.StringIO(content)))["title"] == "'=formula"


def test_books_markup_collects_full_product_details_within_limits(client, source):
    job = poll(client, create_job(client, source, "/books/page-0", actor="product", adapter="books",
                                 allowed_domains=["127.0.0.1"], max_depth=2, max_pages=60, max_records=50))
    assert job["status"] == "COMPLETED" and job["end_reason"] == "record_limit", job
    assert job["metrics"]["unique_records"] == 50
    assert job["metrics"]["pages_visited"] == 53
    assert job["metrics"]["listing_pages"] == 3
    items = records(client, job)
    assert {item["name"] for item in items} == {f"Book {i}" for i in range(50)}
    assert all(item["description"] and item["image_urls"] and item["price"] == "12.35" and item["currency"] == "GBP"
               for item in items)
    assert all("/books/page-" in item["listing_source_url"] for item in items)
    base = f"/api/datasets/{job['dataset_id']}/export"
    assert client.get(base + "/json").json() == items
    assert len(list(csv.DictReader(io.StringIO(client.get(base + "/csv").text)))) == 50


@pytest.mark.parametrize("path,max_pages,reason,key", [
    ("/without-product", 5, "source_exhausted", "pages_without_products"),
    ("/invalid-product", 5, "source_exhausted", "invalid_records"),
    ("/catalog-empty", 1, "page_limit", "pages_without_products"),
])
def test_empty_product_job_reports_reason(client, source, path, max_pages, reason, key):
    job = poll(client, create_job(client, source, path, actor="product", max_pages=max_pages))
    assert (job["status"], job["end_reason"], job["metrics"][key]) == ("FAILED", reason, 1), job


def test_product_falls_back_to_microdata_and_custom_selectors(client, source):
    job = poll(client, create_job(client, source, "/microdata", actor="product"))
    [record] = records(client, job)
    assert (record["name"], record["price"], record["currency"], record["original_price"]) == (
        "Microdata desk", "1234.56", "EUR", "1.234,56",
    )
    job = poll(client, create_job(client, source, "/books/book-0", actor="product", adapter="generic",
                                 product_fields={"name": {"selector": "h1"}, "price": {"selector": ".price_color"}}))
    [record] = records(client, job)
    assert (record["name"], record["price"]) == ("Book 0", "12.35")


@pytest.mark.skip(reason="Browser automation is withheld from v1.0.0")
def test_browser_renders_javascript(client, source, monkeypatch):
    if Path(".tools/playwright").is_dir():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath(".tools/playwright"))
    job = poll(client, create_job(client, source, "/js", mode="browser", wait_for_selector="h1"))
    assert job["status"] == "COMPLETED", (job, client.get(f"/api/jobs/{job['id']}/logs").json())
    assert records(client, job)[0]["text"] == "Rendered fixture"


@pytest.mark.skip(reason="Browser automation is withheld from v1.0.0")
def test_browser_scrolls_before_waiting_for_lazy_content(client, source, monkeypatch):
    if Path(".tools/playwright").is_dir():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath(".tools/playwright"))
    job = poll(client, create_job(client, source, "/scroll", mode="browser", wait_for_selector="h1", scroll_steps=1))
    assert job["status"] == "COMPLETED", job
    assert records(client, job)[0]["text"] == "Loaded by scrolling"


def test_transient_errors_and_rate_limit_are_retried(client, source):
    job = poll(client, create_job(client, source, "/unstable"))
    assert job["status"] == "COMPLETED" and job["metrics"]["retries"] == 1, job
    started = time.monotonic()
    limited = poll(client, create_job(client, source, "/throttle"))
    assert limited["status"] == "COMPLETED", limited
    assert source[2].count("/throttle") == 2 and time.monotonic() - started >= 1


@pytest.mark.asyncio
async def test_timeout_recovers_through_the_crawlee_retry(source, tmp_path):
    from datascraper.actors import ACTORS, WebsiteInput
    from datascraper.engine import run_actor

    attempts = []

    def save(_url, extraction, retries, _following):
        attempts.append((extraction.records[0][1]["title"], retries))
        return True

    await run_actor(ACTORS["website"], WebsiteInput(start_urls=[source[0] + "/timeout"], max_pages=1),
                    tmp_path / "run", save, lambda *args: pytest.fail(str(args)),
                    timeout_seconds=1, fixture_origin=source[1])
    assert attempts == [("Recovered after timeout", 1)]


def test_contact_redaction_is_applied_before_persistence(client, source):
    job = poll(client, create_job(client, source, "/contact", redact_contact_details=True))
    assert records(client, job)[0]["text"] == "Contact [email redacted] or [phone redacted]."


@pytest.mark.parametrize("path,status", [
    ("/forbidden", "BLOCKED"), ("/unauthorized", "BLOCKED"), ("/forbidden-by-robots", "BLOCKED"),
    ("/redirect", "BLOCKED"), ("/large", "FAILED"),
])
def test_source_restrictions(client, source, path, status):
    job = poll(client, create_job(client, source, path))
    assert job["status"] == status, (job, client.get(f"/api/jobs/{job['id']}/logs").json())
    assert job["metrics"]["retries"] == 0
    assert "/forbidden-by-robots" not in source[2]


def test_reject_unsafe_inputs(client):
    for url in ("http://169.254.169.254/", "http://127.0.0.1:8080/", "http://2130706433/", "file:///etc/passwd"):
        result = client.post("/api/jobs", json={"actor_id": "website", "input": {"start_urls": [url]}})
        assert result.status_code == 422
    assert client.get("/api/health", headers={"Host": "example.com"}).status_code == 400
    assert client.post("/api/jobs", headers={"Origin": "https://example.com"}, json={}).status_code == 403
    assert normalize_url("HTTPS://Example.COM:443/doc#anchor") == "https://example.com/doc"
    assert not public_address("::ffff:127.0.0.1")
    with pytest.raises(DestinationDenied):
        DestinationPolicy(frozenset({"example.com"})).validate("https://sub.example.com/")


@pytest.mark.asyncio
async def test_upstream_proxy_receives_only_validated_numeric_destination(monkeypatch):
    connects = []

    async def handle(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        connects.append(request.split(b"\r\n")[0])
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\nverified")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("DATASCRAPER_UPSTREAM_PROXY", f"http://127.0.0.1:{port}")
        upstream = UpstreamProxy.from_environment()
        with pytest.raises(DestinationDenied):
            await DestinationPolicy(frozenset({"127.0.0.1"}), upstream=upstream).connect("http://127.0.0.1/")
        fixture = DestinationPolicy(frozenset({"127.0.0.1"}), ("http", "127.0.0.1", 80), upstream)
        reader, writer = await fixture.connect("http://127.0.0.1/")
        assert await reader.read() == b"verified"
        writer.close()
        await writer.wait_closed()
    assert connects == [b"CONNECT 127.0.0.1:80 HTTP/1.1"]


def test_cancellation_and_recovery(tmp_path, source):
    app = create_app(tmp_path, fixture_origin=source[1])
    source[3].clear()
    with TestClient(app, base_url="http://localhost") as client:
        cancelled = create_job(client, source, "/hold")
        poll(client, cancelled, lambda job: job["status"] == "RUNNING")
        assert client.post(f"/api/jobs/{cancelled}/cancel").json()["status"] == "CANCELLED"
        recovered = create_job(client, source, "/restart")
        poll(client, recovered, lambda job: job["metrics"]["unique_records"] == 1)
    try:
        with TestClient(create_app(tmp_path, fixture_origin=source[1]), base_url="http://localhost") as client:
            assert client.get(f"/api/jobs/{recovered}").json()["status"] == "INTERRUPTED"
            source[3].set()
            assert client.post(f"/api/jobs/{recovered}/resume").status_code == 202
            job = poll(client, recovered)
            assert job["status"] == "COMPLETED", job
            assert [page["title"] for page in records(client, job)] == ["Start", "Hold"]
    finally:
        source[3].set()


@pytest.mark.parametrize("with_images", [False, True])
def test_worker_recovers_after_process_is_terminated(tmp_path, source, with_images):
    source[3].clear()
    offset = len(source[2])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    boot = (
        "import sys, uvicorn; from pathlib import Path; from datascraper.api import create_app; "
        "app=create_app(Path(sys.argv[1]),fixture_origin=('http','127.0.0.1',int(sys.argv[3]))); "
        "uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[2]), log_level='warning')"
    )
    args = [sys.executable, "-c", boot, str(tmp_path), str(port), str(source[1][2])]
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as worker:
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2) as client:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.1)
                else:
                    pytest.fail("Worker process did not start")
                if with_images:
                    job_id = create_job(client, source, "/restart-assets", actor="marketplace", template="mudah",
                                        download_images=True)
                    deadline = time.monotonic() + 10
                    while "/asset-wait.png" not in source[2][offset:] and time.monotonic() < deadline:
                        time.sleep(0.1)
                    assert "/asset-wait.png" in source[2][offset:]
                else:
                    job_id = create_job(client, source, "/restart")
                saved = poll(client, job_id, lambda job: job["metrics"]["unique_records"] == 1)
                assert saved["status"] == "RUNNING"
        finally:
            if worker.poll() is None:
                worker.kill()
            worker.wait(5)
            source[3].set()
    with TestClient(create_app(tmp_path, fixture_origin=source[1]), base_url="http://localhost") as client:
        assert client.get(f"/api/jobs/{job_id}").json()["status"] == "INTERRUPTED"
        assert client.post(f"/api/jobs/{job_id}/resume").status_code == 202
        finished = poll(client, job_id)
        rows = records(client, finished)
        if with_images:
            assert [item["name"] for item in rows] == ["First", "Second"]
            assert finished["metrics"]["image_reuses"] == 1
            assert source[2][offset:].count("/photo.png") == source[2][offset:].count("/copy.png") == 1
            assert len(list((tmp_path / "images").glob("*.png"))) == 1
            assert len({asset["sha256"] for row in rows for asset in row["images"]}) == 1
        else:
            assert [item["title"] for item in rows] == ["Start", "Hold"]


def test_worker_continues_through_bounded_windows(client, source, monkeypatch):
    import datascraper.jobs

    monkeypatch.setattr(datascraper.jobs, "CRAWL_WINDOW", 2)
    offset = len(source[2])
    job = poll(client, create_job(client, source, MARKET_CATALOG + "?q=limits", actor="marketplace",
                                 template="mudah", max_records=6, max_pages=15))
    assert job["status"] == "COMPLETED", job
    assert job["end_reason"] == "record_limit"
    assert job["metrics"]["listing_pages"] == 3 and job["metrics"]["detail_pages"] == 6
    urls = [url for url in source[2][offset:] if url.startswith("/catalog-product-")]
    assert len(urls) == len(set(urls)) == 6


def test_disk_reserve_interrupts_and_resumes_with_image_receipts(client, source, tmp_path, monkeypatch):
    import datascraper.disk

    offset = len(source[2])
    usage = datascraper.disk.shutil.disk_usage(tmp_path)
    low_space = True

    def disk_usage(_path):
        if low_space and any((tmp_path / "images").glob("*.png")):
            return usage._replace(free=0)
        return usage

    monkeypatch.setattr(datascraper.disk.shutil, "disk_usage", disk_usage)
    identifier = create_job(client, source, "/market-images", actor="marketplace", template="mudah",
                            download_images=True, max_image_storage_mib=1)
    stopped = poll(client, identifier)
    assert (stopped["status"], stopped["end_reason"], stopped["metrics"]["failed_requests"]) == (
        "INTERRUPTED", "disk_space", 0,
    )
    assert client.get(f"/api/datasets/{stopped['dataset_id']}/export/json").status_code == 507
    low_space = False
    assert client.post(f"/api/jobs/{identifier}/resume").status_code == 202
    finished = poll(client, identifier)
    assert finished["status"] == "COMPLETED", finished
    assert finished["dataset_id"] == stopped["dataset_id"]
    assert finished["metrics"]["image_reuses"] == 1 and finished["metrics"]["image_storage_limits"] == 1
    assert source[2][offset:].count("/asset-large-a.png") == 1
    assert len(records(client, finished)) == 1
    assert finished["elapsed_seconds"] >= stopped["elapsed_seconds"] > 0


def test_consolidation_keeps_latest_listing_and_preserves_source_batches(client):
    def row(identifier, when, price, url="https://example.com/item"):
        return {"source_id": identifier, "name": f"Desk {identifier}", "source_website": "example.com",
                "source_url": url, "canonical_url": url, "collected_at": when,
                "condition_group": "used", "price": price, "description": "Contact seller@example.org."}

    first = [row("one", "2026-11-25T10:00:00Z", "80"), row("two", "2026-11-24T10:00:00Z", "55")]
    second = [row("one", "2026-11-24T10:00:00Z", "100"),
              row("three", "2026-11-26T10:00:00Z", "65", "https://example.com/three")]
    sources = [client.post("/api/datasets/import?fmt=json", content=json.dumps(values)).json()["id"]
               for values in (first, second)]
    response = client.post("/api/datasets/consolidate", json={"dataset_ids": sources, "name": "Training snapshot"})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["record_count"] == 3
    base = f"/api/datasets/{result['id']}/export/"
    rows = client.get(base + "json").json()
    assert {item["source_id"]: item["price"] for item in rows} == {"one": "80", "two": "55", "three": "65"}
    assert all("seller@example.org" not in item["description"] for item in rows)
    assert client.get(f"/api/datasets/{sources[0]}/records").json() == first
    assert client.get(f"/api/datasets/{sources[1]}/records").json() == second
    expected = rows[1:2]
    assert client.get(base + "json?offset=1&limit=1").json() == expected
    assert [json.loads(line) for line in client.get(base + "jsonl?offset=1&limit=1").text.splitlines()] == expected
    assert len(list(csv.DictReader(io.StringIO(client.get(base + "csv?offset=1&limit=1").text)))) == 1
    assert client.get(base + "json?limit=0").status_code == 422
    with ZipFile(io.BytesIO(client.get(base + "zip?offset=1&limit=1&include_images=false").content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", "records.jsonl"}
        assert [json.loads(line) for line in archive.read("records.jsonl").splitlines()] == expected


def test_progress_eta_uses_active_time_and_clears_when_cancelled(tmp_path):
    from datetime import UTC, datetime, timedelta

    from datascraper.actor_core import CrawlInput, Extraction
    from datascraper.storage import Store

    store = Store(tmp_path)
    config = CrawlInput(start_urls=["https://example.com/"], max_records=10)
    identifier = store.create_job("website", config.model_dump(mode="json"), "Progress fixture")
    assert store.claim() == identifier
    with store.write() as db:
        db.execute("UPDATE jobs SET started_at=? WHERE id=?",
                   ((datetime.now(UTC) - timedelta(seconds=20)).isoformat(), identifier))
    dataset = store.job(identifier)["dataset_id"]
    assert store.job(identifier)["eta_seconds"] is None
    store.save_page(identifier, dataset, "https://example.com/",
                    Extraction([(str(i), {"name": str(i)}) for i in range(5)], []), 0, config)
    running = store.job(identifier)
    assert running["elapsed_seconds"] >= 20
    assert running["records_per_second"] == pytest.approx(5 / running["elapsed_seconds"])
    assert running["eta_seconds"] == pytest.approx(running["elapsed_seconds"])
    assert store.transition(identifier, ("RUNNING",), "CANCELLED", "Fixture cancelled")
    stopped = store.job(identifier)
    assert stopped["elapsed_seconds"] >= running["elapsed_seconds"] - 0.01
    assert stopped["eta_seconds"] is None


def test_import_backup_verify_restore(client):
    imported = client.post("/api/datasets/import?fmt=csv&name=Source", content="name,price\nDesk,32\nChair,25\n")
    assert imported.status_code == 201, imported.text
    original = imported.json()
    backup = client.post(f"/api/datasets/{original['id']}/backup")
    assert backup.status_code == 200, backup.text
    assert backup.headers["content-type"] == "application/zip"
    verified = client.post("/api/datasets/verify", content=backup.content)
    assert verified.json()["record_count"] == 2
    restored = client.post("/api/datasets/restore?name=Recovered", content=backup.content)
    assert restored.status_code == 201, restored.text
    assert restored.json()["id"] != original["id"]
    before = client.get(f"/api/datasets/{original['id']}/records").json()
    after = client.get(f"/api/datasets/{restored.json()['id']}/records").json()
    assert before == after == [{"name": "Desk", "price": "32"}, {"name": "Chair", "price": "25"}]

    unsafe = io.BytesIO()
    with ZipFile(unsafe, "w") as archive:
        archive.writestr("../untrusted.txt", "data")
    assert client.post("/api/datasets/restore", content=unsafe.getvalue()).status_code == 422

    altered = io.BytesIO()
    with ZipFile(io.BytesIO(backup.content)) as original_archive, ZipFile(altered, "w") as changed_archive:
        changed_archive.writestr("manifest.json", original_archive.read("manifest.json"))
        changed_archive.writestr("records.jsonl", original_archive.read("records.jsonl").replace(b"Desk", b"Lamp"))
    assert client.post("/api/datasets/restore", content=altered.getvalue()).status_code == 422
    assert len(client.get("/api/datasets").json()) == 2


def test_json_import_rollback(client):
    response = client.post("/api/datasets/import?fmt=json", content=b'[{"name":"Good"},42]')
    assert response.status_code == 422
    assert client.get("/api/datasets").json() == []


def test_authorized_json_mapping_pagination_and_dedup(client, source):
    job = poll(client, create_job(client, source, "/api-fixture", actor="json-api", max_depth=0,
                                 records_path="items", page_parameter="p", identity_path="id",
                                 field_map={"product_id": "id", "name": "details.name"}, headers={"Accept": "application/json"}))
    assert job["status"] == "COMPLETED", job
    assert job["metrics"]["duplicate_records"] == 1
    assert [record["name"] for record in records(client, job)] == ["Item 1", "Item 2", "Item 3"]


def test_authorized_post_body_and_conditional_get(client, source):
    posted = poll(client, create_job(client, source, "/api-search", actor="json-api", method="POST",
                                    json_body={"search": "Büro desk"}, records_path="results"))
    assert posted["status"] == "COMPLETED", posted
    assert records(client, posted)[0]["name"] == "Büro desk"
    unchanged = poll(client, create_job(client, source, "/conditional", actor="json-api",
                                       headers={"If-None-Match": '"fixture-v1"'}))
    assert unchanged["end_reason"] == "not_modified" and records(client, unchanged) == []


def test_sitemap_and_marketplace_use_shared_crawler(client, source):
    discovery = poll(client, create_job(client, source, "/sitemap.xml", actor="discovery", provider="sitemap", max_depth=0))
    assert discovery["status"] == "COMPLETED", discovery
    assert [item["url"] for item in records(client, discovery)] == [source[0] + "/product"]
    feed = poll(client, create_job(client, source, "/feed.xml", actor="discovery", provider="rss", query="chair"))
    assert records(client, feed)[0]["title"] == "Chair listing"
    marketplace = poll(client, create_job(client, source, "/market", actor="marketplace", template="mudah"))
    [item] = records(client, marketplace)
    assert (item["source_id"], item["price"], item["currency"], item["condition"]) == ("MD-1", "32.50", "MYR", "Used - Good")
    carousell = poll(client, create_job(client, source, "/carousell", actor="marketplace", template="carousell"))
    [item] = records(client, carousell)
    assert (item["source_id"], item["condition"], item["original_condition"]) == ("C-1", "Used", "https://schema.org/UsedCondition")
    assert client.get("/api/actors/marketplace").json()["verification"] == "fixture_templates"


def test_marketplace_merges_details_and_associates_images_with_combined_exports(client, source, tmp_path):
    job = poll(client, create_job(client, source, "/market-v2", actor="marketplace", template="mudah",
                                 start_url_type="listing", max_pages=12, max_records=10, download_images=True,
                                 max_images_per_product=4, category_map={"Home & Living": "Furniture"}))
    assert job["status"] == "PARTIAL", job
    metrics = job["metrics"]
    assert (metrics["listing_pages"], metrics["detail_pages"], metrics["detail_request_failures"]) == (2, 4, 1)
    assert (metrics["detail_extraction_failures"], metrics["duplicate_records"], metrics["unique_records"]) == (1, 1, 4)
    assert (metrics["image_download_attempts"], metrics["image_downloads"], metrics["image_download_failures"]) == (4, 3, 1)
    assert "/never-fetch.png" not in source[2]
    products = records(client, job)
    desk, blocked, plain, refurbished = [next(record for record in products if record["source_id"] == str(source_id))
                                         for source_id in range(90101, 90105)]
    assert (desk["name"], desk["description"], desk["brand"], desk["model"]) == (
        "Oak study desk", "Solid oak desk. One small scratch.", "DeskCo", "Study 2",
    )
    assert (desk["price"], desk["currency"], desk["price_type"], desk["advertised_original_price"]) == (
        "75.00", "MYR", "advertised_listing", "100.00",
    )
    assert (desk["category"], desk["original_category"], desk["subcategory"], desk["published_at"]) == (
        "Furniture", "Home & Living", "Desks", "2026-11-20",
    )
    assert (desk["location"], desk["original_location"], desk["availability"], desk["condition_group"]) == (
        "Skudai, Johor", "Skudai, Johor", "In stock", "used",
    )
    assert desk["listing_source_url"] == source[0] + "/market-v2"
    assert desk["detail_source_url"] == source[0] + "/desk-90101.htm"
    assert desk["image_urls"] == [source[0] + ref for ref in
                                  ("/copy.png", "/redirect-photo", "/image-blocked-redirect", "/photo.png")]
    assets = desk["images"]
    assert [item["download_status"] for item in assets] == ["downloaded", "downloaded", "blocked", "downloaded"]
    assert assets[1]["resolved_image_url"] == source[0] + "/photo.png"
    assert assets[3]["source_url"] == source[0] + "/market-v2"
    assert len({assets[i]["local_image_path"] for i in (0, 1, 3)}) == 1
    assert len(list((tmp_path / "images").glob("*.png"))) == 1
    assert (blocked["detail_status"], blocked["condition_group"], blocked["description"]) == ("blocked", "new", None)
    assert (plain["detail_status"], plain["condition_group"]) == ("missing_product", "unknown")
    assert (refurbished["detail_status"], refurbished["condition_group"]) == ("partial", "refurbished")

    path = f"/api/datasets/{job['dataset_id']}"
    quality = client.get(path + "/quality").json()
    assert (quality["product_records"], quality["downloaded_images"], quality["unique_product_images"]) == (4, 3, 1)
    assert next(item for item in quality["fields"] if item["field"] == "description")["missing"] == 2
    assert client.get(path + "/export/json").json() == products
    assert [json.loads(line) for line in client.get(path + "/export/jsonl").text.splitlines()] == products
    assert len(list(csv.DictReader(io.StringIO(client.get(path + "/export/csv").text)))) == 4
    with ZipFile(io.BytesIO(client.get(path + "/export/zip").content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", "records.jsonl", assets[0]["local_image_path"]}
        assert [json.loads(line) for line in archive.read("records.jsonl").splitlines()] == products
    backup = client.post(path + "/backup?include_images=true")
    assert backup.status_code == 200
    assert len(client.post("/api/datasets/verify", content=backup.content).json()["image_checksums"]) == 1
    assert client.post("/api/datasets/restore", content=backup.content).status_code == 201


def test_marketplace_listing_only_limits_and_detail_filters(client, source):
    offset = len(source[2])
    listing = poll(client, create_job(client, source, "/market-v2", actor="marketplace", template="mudah",
                                     collection_mode="listing_only", start_url_type="listing", max_listing_requests=1,
                                     conditions=["new", "unknown"], min_price=70, max_price=80, price_currency="MYR"))
    assert listing["end_reason"] == "listing_limit", listing
    assert listing["metrics"]["requests_completed"] == 1
    assert {item["condition_group"] for item in records(client, listing)} == {"new", "unknown"}
    assert not any(ref.endswith(".htm") for ref in source[2][offset:])
    limited = poll(client, create_job(client, source, "/market-v2", actor="marketplace", template="mudah",
                                     max_detail_requests=1, max_requests=5))
    assert limited["end_reason"] == "detail_limit", limited
    assert (limited["metrics"]["requests_completed"], limited["metrics"]["detail_pages"]) == (3, 1)
    assert limited["metrics"]["unique_records"] == 4
    assert sum(item["detail_status"] == "detail_limit" for item in records(client, limited)) == 3
    filtered = poll(client, create_job(client, source, "/market-v2", actor="marketplace", template="mudah",
                                      max_detail_requests=1, conditions=["used"], location_contains="skudai",
                                      subcategories=["desks"], min_price=75, max_price=75))
    [desk] = records(client, filtered)
    assert desk["name"] == "Oak study desk"
    assert filtered["metrics"]["filtered_records"] == 4


def test_carousell_merges_item_list_and_detail_structured_data(client, source):
    job = poll(client, create_job(client, source, "/carousell-v2", actor="marketplace", template="carousell"))
    [product] = records(client, job)
    assert (job["metrics"]["listing_pages"], job["metrics"]["detail_pages"], job["metrics"]["unique_records"]) == (2, 1, 1)
    assert (product["source_id"], product["name"], product["price"], product["currency"]) == (
        "42212", "Pocket camera", "149", "MYR",
    )
    assert (product["location"], product["condition_group"], product["original_condition"]) == (
        "Skudai, Johor", "used", "Like new",
    )
    assert (product["description"], product["published_at"], product["model"], product["brand"]) == (
        "Compact camera with box.", "2026-11-20T08:00:00+08:00", "Pocket II", "Fixture Camera Co",
    )
    assert product["image_urls"] == [source[0] + "/photo.png"]


def test_mudah_cdn_configuration_is_exact_opt_in_and_https_only():
    config = MarketplaceInput(start_urls=["https://www.mudah.my/furniture-for-sale"], template="mudah",
                              download_images=True)
    assert not config.scoped_image_hosts
    config = config.model_copy(update={"allow_mudah_image_cdn": True})
    assert config.scoped_image_hosts == {"cdn.rnudah.com", "img.rnudah.com"}
    assert config.uses_image_cdn("https://www.mudah.my/source")
    assert not config.uses_image_cdn("https://other.example/source")
    assert not config.model_copy(update={"template": "custom"}).scoped_image_hosts
    policy = DestinationPolicy(config.domains)
    cdn = replace(policy, hosts=policy.hosts | config.scoped_image_hosts, https_only_hosts=config.scoped_image_hosts)
    assert cdn.validate("https://cdn.rnudah.com/images/plain/photo.jpg")
    assert cdn.validate("https://img.rnudah.com/grids/30/photo.jpg")
    with pytest.raises(DestinationDenied, match="allowlist"):
        policy.validate("https://cdn.rnudah.com/images/plain/photo.jpg")
    for destination in ("http://cdn.rnudah.com/photo.jpg", "https://cdn.rnudah.com:8443/photo.jpg",
                        "https://sub.cdn.rnudah.com/photo.jpg", "https://127.0.0.1/photo.jpg"):
        with pytest.raises(DestinationDenied):
            cdn.validate(destination)


def test_mudah_button_pagination_reaches_fifty_unique_used_products(client, source):
    offset = len(source[2])
    job = poll(client, create_job(client, source, MARKET_CATALOG + "?q=oak+desk&price=10-120", actor="marketplace",
                                 template="mudah", conditions=["used"], max_records=50, max_pages=150,
                                 max_requests=150, max_listing_requests=10, max_detail_requests=120))
    assert job["end_reason"] == "record_limit", job
    metrics = job["metrics"]
    assert (metrics["listing_pages"], metrics["listing_pages_with_next"], metrics["detail_pages"]) == (2, 2, 57)
    assert (metrics["unique_records"], metrics["filtered_records"], metrics["detail_extraction_failures"]) == (50, 6, 1)
    assert metrics["duplicate_records"] == 0 and metrics["failed_requests"] == 0
    assert {item["source_id"] for item in records(client, job)} == {str(value) for value in range(92008, 92058)}
    assert all(item["condition_group"] == "used" for item in records(client, job))
    visited = source[2][offset:]
    assert [parse_qs(urlsplit(url).query) for url in visited if urlsplit(url).path == MARKET_CATALOG] == [
        {"q": ["oak desk"], "price": ["10-120"]}, {"q": ["oak desk"], "price": ["10-120"], "o": ["2"]},
    ]
    assert visited.count("/catalog-product-92045.htm") == 1


@pytest.mark.parametrize("mode, limits, expected", [
    ("limits", {"max_listing_requests": 1}, (1, 2, "listing_limit")),
    ("limits", {"max_requests": 4}, (2, 2, "request_limit")),
    ("repeat", {}, (2, 2, "source_exhausted")),
])
def test_mudah_pager_respects_request_limits_and_ignores_repeated_first_page(client, source, mode, limits, expected):
    job = poll(client, create_job(client, source, MARKET_CATALOG + f"?q={mode}", actor="marketplace",
                                 template="mudah", **limits))
    metrics = job["metrics"]
    assert (metrics["listing_pages"], metrics["detail_pages"], job["end_reason"]) == expected
    assert (metrics["listing_pagination_mismatch"] == 1) is (mode == "repeat")
    assert metrics["unique_records"] == 2


def test_mudah_description_variants_and_privacy_defaults(client, source):
    job = poll(client, create_job(client, source, "/description-tab-92401.htm", actor="marketplace", template="mudah",
                                 start_urls=[source[0] + f"/description-{variant}-{identity}.htm"
                                             for variant, identity in (("tab", 92401), ("state", 92402),
                                                                       ("meta", 92403), ("absent", 92404))]))
    assert job["input"]["redact_contact_details"] is True
    assert job["metrics"]["detail_field_description"] == 3
    rows = {row["source_id"]: row for row in records(client, job)}
    assert rows["92401"]["description"] == "Solid oak. Minor scratches."
    assert rows["92401"]["location"] == "Johor - Skudai"
    assert rows["92402"]["description"] == "Wooden chair. Call [phone redacted]."
    assert rows["92403"]["description"] == "Solid study chair with spare seat."
    assert rows["92404"]["description"] is None


def test_mudah_redacts_listing_candidates_before_persistence_and_export(client, source, tmp_path):
    job = poll(client, create_job(client, source, "/privacy-fallback", actor="marketplace", template="mudah",
                                 download_images=True))
    [product] = records(client, job)
    assert product["detail_status"] == "missing_product"
    assert "[phone redacted]" in product["name"]
    assert product["description"] == "Solid oak. [address redacted]. Email [email redacted]."
    assert product["location"] == product["original_location"] == "Skudai, Johor"
    base = f"/api/datasets/{job['dataset_id']}/export"
    with ZipFile(io.BytesIO(client.get(base + "/zip").content)) as archive:
        zipped = archive.read("records.jsonl")
        assert json.loads(zipped) == product
        assert product["images"][0]["local_image_path"] in archive.namelist()
    for data in ((tmp_path / "datascraper.sqlite3").read_bytes(),
                 client.get(base + "/csv").content, client.get(base + "/json").content, zipped):
        assert all(value.encode() not in data for value in (PRIVATE_NUMBER, PRIVATE_EMAIL, PRIVATE_ADDRESS))


def test_contact_filter_masks_local_numbers_and_keeps_general_location_and_furniture_dimensions():
    from datascraper.actor_core import redact_contacts

    record = {
        "description": "Desk 120 x 80 cm. Call (03) 2345 6789 or 011 2345 6789. 17 Oak Street, Skudai.",
        "location": "Alamat: Block C-17, Lorong Contoh 4, 81300 Skudai, Johor",
        "source_id": "0123456789",
    }
    redact_contacts(record)
    assert record == {
        "description": "Desk 120 x 80 cm. Call [phone redacted] or [phone redacted]. [address redacted], Skudai.",
        "location": "Skudai, Johor",
        "source_id": "0123456789",
    }


@pytest.mark.asyncio
async def test_mudah_cdn_policy_rejects_private_dns_before_connecting(monkeypatch):
    async def private_dns(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", private_dns)
    hosts = frozenset({"cdn.rnudah.com"})
    with pytest.raises(DestinationDenied, match="DNS returned a private or reserved destination"):
        await DestinationPolicy(hosts, https_only_hosts=hosts).connect("https://cdn.rnudah.com/photo.jpg")


def test_mudah_semantic_detail_status_and_scoped_image_export(client, source, monkeypatch):
    from datascraper import source_actors

    cdn_hosts = frozenset({"cdn.fixture.test", "img.fixture.test"})
    monkeypatch.setattr(source_actors, "MUDAH_PAGE_HOSTS", frozenset({"127.0.0.1"}))
    monkeypatch.setattr(source_actors, "MUDAH_IMAGE_HOSTS", cdn_hosts)
    validate, connect = DestinationPolicy.validate, DestinationPolicy.connect

    # Deterministic fixture hosts use HTTP. A separate policy test asserts HTTPS for the actual hosts.
    def fixture_validate(policy, url):
        if urlsplit(url).hostname in cdn_hosts:
            policy = replace(policy, https_only_hosts=frozenset())
        return validate(policy, url)

    async def fixture_connect(policy, url):
        if urlsplit(fixture_validate(policy, url)).hostname in cdn_hosts:
            return await asyncio.open_connection("127.0.0.1", source[1][2])
        return await connect(policy, url)

    monkeypatch.setattr(DestinationPolicy, "validate", fixture_validate)
    monkeypatch.setattr(DestinationPolicy, "connect", fixture_connect)
    options = {"template": "mudah", "download_images": True, "max_records": 2}
    disabled = poll(client, create_job(client, source, "/mudah-semantic", actor="marketplace", **options))
    assert disabled["metrics"]["image_download_attempts"] == 5
    assert disabled["metrics"]["image_downloads"] == 0
    assert all("outside the Actor allowlist" in image["download_error_detail"]
               for item in records(client, disabled) for image in item["images"])

    enabled = poll(client, create_job(client, source, "/mudah-semantic", actor="marketplace",
                                      allow_mudah_image_cdn=True, **options))
    metrics = enabled["metrics"]
    assert (metrics["detail_pages"], metrics["details_complete"], metrics["details_partial"]) == (2, 1, 1), enabled
    assert metrics["detail_field_image"] == 2
    assert metrics["detail_unparsed_publication_date"] == 1
    assert all(metrics[f"detail_field_{field}"] == 1 for field in
               ("description", "location", "category", "subcategory", "published_at", "brand", "model"))
    assert (metrics["details_queued"], metrics["image_downloads"], metrics["image_download_failures"]) == (2, 3, 2)
    chair, desk = sorted(records(client, enabled), key=lambda row: row["source_id"])
    assert (chair["description"], chair["location"], chair["category"], chair["subcategory"]) == (
        "Oak chair. Seat has minor wear.", "Johor - Skudai", "Furniture", "Chairs",
    )
    assert (chair["brand"], chair["model"], chair["published_at"]) == ("Fixture Co", "Chair II", "2026-11-25T09:30:00+08:00")
    assert chair["detail_status"] == "enriched" and chair["detail_missing_fields"] == []
    assert desk["detail_status"] == "partial" and desk["original_published_at"] == "Today 10:15"
    assert desk["published_at"] is None and "published_at" in desk["detail_missing_fields"]
    assert "disallowed by robots.txt" in chair["images"][2]["download_error_detail"]
    assert "outside the Actor allowlist" in chair["images"][3]["download_error_detail"]
    assert {"/never-fetch.png", "/not-a-document-91003.htm", "/seller.png"}.isdisjoint(source[2])

    path = f"/api/datasets/{enabled['dataset_id']}/export"
    [chair_csv, desk_csv] = sorted(csv.DictReader(io.StringIO(client.get(path + "/csv").text)), key=lambda row: row["source_id"])
    assert json.loads(chair_csv["images"]) == chair["images"]
    assert desk_csv["detail_status"] == "partial"
    assert chair["images"][0]["local_image_path"] == desk["images"][0]["local_image_path"]
    with ZipFile(io.BytesIO(client.get(path + "/zip").content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", "records.jsonl", chair["images"][0]["local_image_path"]}
        assert [json.loads(line) for line in archive.read("records.jsonl").splitlines()] == client.get(path + "/json").json()


def test_marketplace_image_storage_budget_counts_unique_content(client, source):
    job = poll(client, create_job(client, source, "/market-images", actor="marketplace", template="mudah",
                                 download_images=True, max_image_storage_mib=1))
    [product] = records(client, job)
    assets = product["images"]
    assert job["metrics"]["image_storage_limits"] == 1
    assert [item["download_status"] for item in assets] == ["downloaded", "failed", "downloaded"]
    assert assets[0]["local_image_path"] == assets[2]["local_image_path"]
    quality = client.get(f"/api/datasets/{job['dataset_id']}/quality").json()
    assert (quality["unique_product_images"], quality["product_image_bytes"]) == (1, assets[0]["size_bytes"])


def test_marketplace_resumes_staged_records_without_visiting_listing_again(client, source):
    offset = len(source[2])
    job_id = create_job(client, source, "/market-v2", actor="marketplace", template="mudah", max_detail_requests=1,
                        download_images=True, request_delay=0.6)
    running = poll(client, job_id, lambda job: job["metrics"]["listing_pages"] >= 1)
    assert client.post(f"/api/jobs/{job_id}/cancel").json()["status"] == "CANCELLED"
    assert client.post(f"/api/jobs/{job_id}/resume").status_code == 202
    resumed = poll(client, job_id)
    assert resumed["dataset_id"] == running["dataset_id"]
    assert resumed["status"] == "COMPLETED", resumed
    assert resumed["metrics"]["unique_records"] == 4
    assert source[2][offset:].count("/market-v2") == 1


def test_searxng_filters_deduplicates_and_passes_urls_to_marketplace(client, source):
    job = poll(client, create_job(client, source, "/searx-fixture", actor="discovery", provider="searxng",
                                 query="oak", category="furniture", url_contains=".htm", max_pages=3,
                                 result_domains=["127.0.0.1"]))
    assert job["metrics"]["pages_visited"] == 3
    assert job["metrics"]["duplicate_records"] == 1
    url = f"/api/datasets/{job['dataset_id']}/discovered-urls"
    assert client.get(url).json() == [source[0] + "/desk-90101.htm", source[0] + "/refurb-90104.htm"]
    assert client.get(url, params={"offset": 1}).json() == [source[0] + "/refurb-90104.htm"]
    downstream = client.post("/api/jobs", json={"actor_id": "marketplace", "input": {
        "start_urls": client.get(url, params={"search": "desk"}).json(),
        "start_url_type": "detail", "template": "mudah", "request_delay": 0.2,
    }})
    assert downstream.status_code == 202
    [item] = records(client, poll(client, downstream.json()["id"]))
    assert item["name"] == "Oak study desk"


@pytest.fixture
def local_searxng():
    calls = []
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime="application/json", **headers):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            with suppress(OSError):
                self.wfile.write(body)

        def do_GET(self):
            calls.append(("GET", self.path))
            if self.path == "/robots.txt":
                rules = b"User-agent: *\nDisallow: /*?*q=*\n"
                if server.block_search:
                    rules += b"Disallow: /search\n"
                self.reply(200, rules, "text/plain")
            else:
                self.reply(404, b"")

        def do_POST(self):
            data = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            calls.append(("POST", self.path, data))
            if self.headers["Content-Type"] != "application/x-www-form-urlencoded" or data.get("format") != ["json"]:
                self.reply(400, b"")
                return
            match data.get("q"):
                case ["redirect"]:
                    self.reply(307, b"", Location="/private")
                case ["timeout"]:
                    release.wait(10)
                    self.reply(200, b'{"results": []}')
                case ["denied"]:
                    self.reply(403, b"")
                case ["malformed"]:
                    self.reply(200, b'{"results": false}')
                case ["solar system & moons"]:
                    urls = ["HTTPS://BOOKS.TOSCRAPE.COM:443/example#ref", "https://example.org/ignored"]
                    if data.get("pageno") == ["2"]:
                        urls = ["https://books.toscrape.com/example", "https://books.toscrape.com/second"]
                    body = json.dumps({"results": [{"url": url, "title": "Fixture title"} for url in urls]})
                    self.reply(200, body.encode())
                case ["SQLite database"]:
                    self.reply(200, b'{"results": [{"url":"https://sqlite.org/", "title":"SQLite"}]}')
                case _:
                    self.reply(400, b"")

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.block_search = False
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f"http://127.0.0.1:{server.server_port}/search", calls
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


def test_local_searxng_opt_in_keyword_discovery_and_scope(tmp_path, local_searxng, monkeypatch):
    _, endpoint, calls = local_searxng
    config = {"start_urls": [endpoint], "provider": "searxng", "query": " solar system & ", "category": "moons",
              "request_delay": 0.2, "max_pages": 2, "result_domains": ["books.toscrape.com"]}
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        monkeypatch.delenv("DATASCRAPER_SEARXNG_URL", raising=False)
        assert client.post("/api/jobs", json={"actor_id": "discovery", "input": config}).status_code == 422
        monkeypatch.setenv("DATASCRAPER_SEARXNG_URL", endpoint)
        for actor, inputs in (
            ("website", {"start_urls": [endpoint]}),
            ("discovery", config | {"provider": "json_api"}),
            ("discovery", config | {"start_urls": [endpoint.replace("/search", "/private")]}),
            ("discovery", config | {"start_urls": ["http://127.0.0.1:1/search"]}),
            ("discovery", config | {"start_urls": [endpoint, "https://example.org/search"]}),
        ):
            assert client.post("/api/jobs", json={"actor_id": actor, "input": inputs}).status_code == 422
        assert not calls
        response = client.post("/api/jobs", json={"actor_id": "discovery", "input": config})
        assert response.status_code == 202, response.text
        job = poll(client, response.json()["id"])
        assert job["status"] == "COMPLETED", job
        assert job["metrics"]["duplicate_records"] == 1
        assert [row["url"] for row in records(client, job)] == [
            "https://books.toscrape.com/example", "https://books.toscrape.com/second",
        ]
        assert calls == [("GET", "/robots.txt")] + [
            ("POST", f"/search?pageno={page}", {"q": ["solar system & moons"], "format": ["json"], "pageno": [page]})
            for page in ("1", "2")
        ]


@pytest.mark.parametrize(("query", "status", "message"), [
    ("redirect", "BLOCKED", "redirected the search request"),
    ("denied", "BLOCKED", "Check that JSON search is enabled"),
    ("malformed", "FAILED", "invalid JSON result list"),
    ("timeout", "FAILED", "timed out"),
    ("robots", "BLOCKED", "Disallowed by robots.txt"),
])
def test_local_searxng_search_errors(tmp_path, local_searxng, monkeypatch, query, status, message):
    server, endpoint, calls = local_searxng
    server.block_search = query == "robots"
    monkeypatch.setenv("DATASCRAPER_SEARXNG_URL", endpoint)
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        assert client.patch("/api/settings", json={"request_timeout_seconds": 5}).status_code == 200
        job = poll(client, create_job(client, (endpoint,), "", actor="discovery", provider="searxng", query=query))
        assert job["status"] == status, job
        assert job["metrics"]["unique_records"] == 0
        assert message in client.get(f"/api/jobs/{job['id']}/logs").text
        assert [call[0] for call in calls] == (["GET"] if server.block_search else ["GET", "POST"])


def test_local_searxng_unavailable_other_actors_continue(client, source, monkeypatch):
    with closing(socket.socket()) as stopped:
        stopped.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{stopped.getsockname()[1]}/search"
        monkeypatch.setenv("DATASCRAPER_SEARXNG_URL", endpoint)
        job = poll(client, create_job(client, (endpoint,), "", actor="discovery", provider="searxng", query="books"))
        assert job["status"] == "FAILED", job
        assert "Local SearXNG robots.txt is unavailable" in client.get(f"/api/jobs/{job['id']}/logs").text
        assert client.get("/api/health").status_code == 200
        assert poll(client, create_job(client, source, "/product", max_pages=1))["status"] == "COMPLETED"


@pytest.mark.skip(reason="Browser automation is withheld from v1.0.0")
def test_marketplace_browser_scroll_collects_lazy_listing(client, source, monkeypatch):
    if Path(".tools/playwright").is_dir():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath(".tools/playwright"))
    job = poll(client, create_job(client, source, "/market-scroll", actor="marketplace", template="mudah",
                                 mode="browser", collection_mode="listing_only", scroll_steps=1, max_pages=1))
    [item] = records(client, job)
    assert (item["name"], item["source_id"], item["detail_status"]) == ("Scrolled desk", "90101", "not_requested")


def test_image_signatures_metadata_content_dedup_and_archive(client, source, tmp_path):
    from datascraper.archive import read_backup
    from datascraper.storage import Store

    job = poll(client, create_job(client, source, "/image-page", actor="images", download_images=True, max_depth=0))
    assert job["status"] == "COMPLETED", job
    items = records(client, job)
    assert [item["download_status"] for item in items] == ["downloaded", "downloaded", "failed", "blocked"]
    assert items[0]["local_image_path"] == items[1]["local_image_path"]
    assert items[0]["license"] == source[0] + "/license"
    assert len(list((tmp_path / "images").glob("*.png"))) == 1
    assert "/never-fetch.png" not in source[2]
    dataset = job["dataset_id"]
    export = client.get(f"/api/datasets/{dataset}/export/zip")
    assert export.status_code == 200, export.text
    with ZipFile(io.BytesIO(export.content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", items[0]["local_image_path"]}
    backup = client.post(f"/api/datasets/{dataset}/backup?include_images=true")
    assert backup.status_code == 200
    assert len(client.post("/api/datasets/verify", content=backup.content).json()["image_checksums"]) == 1
    assert client.post("/api/datasets/restore", content=backup.content).status_code == 201
    portable = Store(tmp_path / "portable")
    _, restored = read_backup(io.BytesIO(backup.content), portable)
    assert (portable.root / items[0]["local_image_path"]).is_file()
    assert portable.dataset(restored)["record_count"] == 4


def test_dataset_quality_filtered_export_history_and_explicit_deletion(client):
    response = client.post("/api/datasets/import?fmt=json", content=b'[{"name":"Desk","brand":null},{"name":"Chair"}]')
    dataset_id = response.json()["id"]
    url = f"/api/datasets/{dataset_id}"
    assert {item["field"]: item["missing"] for item in client.get(f"{url}/quality").json()["fields"]} == {"brand": 2, "name": 0}
    assert client.get(f"{url}/export/json?search=Desk&columns=name").json() == [{"name": "Desk"}]
    assert len(client.get(f"{url}/exports").json()) == 1
    assert client.delete(f"{url}?confirmation=invalid").status_code == 422
    assert client.delete(f"{url}?confirmation={dataset_id}").status_code == 204
    assert client.get(url).status_code == 404


def test_saved_inputs_and_schedule_are_durable_without_duplicate_runs(source, tmp_path):
    from datascraper.automation import Automation, ScheduleInput
    from datascraper.storage import Store

    config = {"start_urls": [source[0] + "/"], "max_pages": 1}
    with TestClient(create_app(tmp_path, fixture_origin=source[1]), base_url="http://localhost") as client:
        saved = client.post("/api/actor-configs", json={"name": "Books", "actor_id": "website", "input": config})
        assert saved.status_code == 201, saved.text
        assert client.patch("/api/settings", json={"request_timeout_seconds": 15}).json()["request_timeout_seconds"] == 15
        assert client.patch("/api/settings", json={"browser_concurrency_limit": 99}).status_code == 422
    store = Store(tmp_path)
    automation = Automation(store)
    assert automation.settings().request_timeout_seconds == 15
    assert automation.get_input(saved.json()["id"])["input"]["start_urls"] == config["start_urls"]
    schedule = automation.create_schedule(ScheduleInput(name="Periodic collection", actor_id="website", input=config), config)
    [job_id] = automation.enqueue_due(schedule["next_run"])
    assert Automation(Store(tmp_path)).enqueue_due(schedule["next_run"]) == []
    assert store.job(job_id)["status"] == "QUEUED"
    with TestClient(create_app(tmp_path, fixture_origin=source[1]), base_url="http://localhost") as client:
        assert poll(client, job_id)["status"] == "COMPLETED"
        assert client.patch(f"/api/schedules/{schedule['id']}", json={"enabled": False}).json()["enabled"] == 0


def template_document(actor="website", **settings):
    return {"format": "datascraper.actor-config", "version": 1, "configuration": {
        "name": "Sample configuration", "actor_id": actor,
        "input": {"start_urls": ["https://example.org/"], **settings},
    }}


def test_template_round_trip_between_storage_roots(tmp_path):
    configuration = template_document("css", item_selector="article", field_selectors={"title": {"selector": "h2"}})
    configuration["configuration"]["name"] = "Catalogue – Ålesund"
    with TestClient(create_app(tmp_path / "source"), base_url="http://localhost") as client:
        saved = client.post("/api/actor-configs", json=configuration["configuration"]).raise_for_status().json()
        response = client.get(f"/api/actor-configs/{saved['id']}/export").raise_for_status()
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.headers["cache-control"] == "no-store"
        assert set(response.json()) == {"format", "version", "configuration"}
        assert saved["id"] not in response.text
        assert str(tmp_path) not in response.text
        windows_json = response.content.decode("utf-8").replace("\n", "\r\n").encode("utf-8-sig")
    with TestClient(create_app(tmp_path / "recipient"), base_url="http://localhost") as client:
        result = client.post("/api/actor-configs/import", content=windows_json).raise_for_status().json()
        assert all(result[key] == saved[key] for key in ("name", "actor_id", "input", "dataset_name"))
        assert result["id"] != saved["id"]
        assert client.get("/api/jobs").json() == client.get("/api/datasets").json() == []
        result["input"]["max_records"] = 5
        copy = {key: result[key] for key in ("name", "actor_id", "input", "dataset_name")}
        copy["name"] += " copy"
        duplicate = client.post("/api/actor-configs", json=copy).raise_for_status().json()
        assert duplicate["input"]["max_records"] == 5
        assert client.get(f"/api/actor-configs/{result['id']}").json()["input"]["max_records"] == 100


def test_template_export_excludes_credentials_and_preserves_local_configuration(client, monkeypatch):
    key = "DATASCRAPER_SECRET_TEST_TEMPLATE"
    monkeypatch.setenv(key, "fixture-value-kept-in-environment")
    configuration = template_document("json-api", browser_session="work-profile",
                                      secret_headers={"Authorization": key, "Cookie": key},
                                      headers={"User-Agent": "Bearer fixture-secret-value"})["configuration"]
    saved = client.post("/api/actor-configs", json=configuration).raise_for_status().json()
    response = client.get(f"/api/actor-configs/{saved['id']}/export").raise_for_status()
    cleaned = response.json()["configuration"]["input"]
    assert {"browser_session", "secret_headers", "headers"}.isdisjoint(cleaned)
    assert all(value not in response.text for value in (key, "work-profile", "fixture-secret-value",
                                                         "fixture-value-kept-in-environment"))
    assert client.get(f"/api/actor-configs/{saved['id']}").json() == saved
    imported = client.post("/api/actor-configs/import", content=response.content).raise_for_status().json()
    assert imported["input"]["browser_session"] is None and imported["input"]["secret_headers"] == {}


@pytest.mark.parametrize("actor, settings", [
    ("website", {"start_urls": ["https://example.org/?access_token=fixture-value"]}),
    ("json-api", {"method": "POST", "json_body": {"nested": {"password": "fixture-value"}}}),
    ("json-api", {"query_parameters": {"key": "fixture-value"}}),
    ("discovery", {"query": "Bearer fixture-value"}),
])
def test_template_export_refuses_values_that_need_local_review(client, actor, settings):
    saved = client.post("/api/actor-configs", json=template_document(actor, **settings)["configuration"])
    assert saved.status_code == 201, saved.text
    response = client.get(f"/api/actor-configs/{saved.json()['id']}/export")
    assert response.status_code == 422
    assert "fixture-value" not in response.text


@pytest.mark.parametrize("document", [
    template_document() | {"version": True},
    template_document() | {"version": 2},
    template_document() | {"command": "untrusted code"},
    template_document(actor="not-installed"),
    template_document("css", item_selector="[", field_selectors={"title": {"selector": "h2"}}),
    template_document(max_pages=0),
    template_document(mode="shell"),
    template_document(start_urls=["http://127.0.0.1:9000/private"]),
    template_document(start_urls=["https://user:password@example.org/"]),
    template_document(start_urls=["https://example.org/?id=example"]),
    template_document(start_urls=["https://example.org/#access_token=fixture-value"]),
    template_document(browser_session="private-profile"),
    template_document("json-api", headers={"Cookie": "value"}),
    template_document("json-api", secret_headers={"Cookie": "DATASCRAPER_SECRET_TEST"}),
    template_document("marketplace", reference_dataset_id="a" * 32),
    template_document("discovery", query='C:\\Users\\demo\\session.json'),
    template_document("discovery", query='Please read C:\\Users\\demo\\session.json'),
    template_document("discovery", query='\\\\host\\share\\data.csv'),
    template_document("discovery", query='/home/demo/private.json'),
    template_document("discovery", query='file:///tmp/secrets.json'),
])
def test_template_import_rejects_unsafe_or_invalid_configuration(client, document):
    response = client.post("/api/actor-configs/import", json=document)
    assert response.status_code == 422, response.text
    assert client.get("/api/actor-configs").json() == client.get("/api/jobs").json() == []


@pytest.mark.parametrize("raw, status", [
    (b"not JSON", 422),
    (b"\xff\xfe", 422),
    (b'{"version":1,"version":2}', 422),
    (b'{"version":NaN}', 422),
    (b"8" * 5000, 422),
    (b" " * (256 * 1024 + 1), 413),
])
def test_template_file_parsing_and_size_limits(client, raw, status):
    assert client.post("/api/actor-configs/import", content=raw).status_code == status


def test_custom_actor_remains_local_and_import_never_invokes_it(client, monkeypatch):
    from datascraper.actor_core import CrawlInput
    from datascraper.actors import ACTORS

    class CustomInput(CrawlInput):
        @classmethod
        def model_validate(cls, *args, **kwargs):
            pytest.fail("A portable import must never invoke custom validation")

    custom = replace(ACTORS["website"], id="custom-example", model=CustomInput)
    monkeypatch.setitem(ACTORS, custom.id, custom)
    actors = {item["id"]: item["origin"] for item in client.get("/api/actors").json()}
    assert actors.pop(custom.id) == "custom" and set(actors.values()) == {"built_in"} and len(actors) == 7
    assert client.post("/api/actor-configs/import", json=template_document(custom.id)).status_code == 422


def test_json_api_reports_invalid_source_records(client, source):
    job = poll(client, create_job(client, source, "/phase-b/invalid.json", actor="json-api", max_pages=1))
    assert job["status"] == "FAILED"
    assert "Source record validation failed (1)" in job["message"]


@pytest.mark.parametrize(("example", "fixture_path", "field", "expected"), [
    ("website-crawl", "/phase-b/quotes", "title", ["Quotes fixture", "Next page"]),
    ("structured-website", "/phase-b/quotes", "quote", ["First quote", "Second quote"]),
    ("product-catalogue", "/books/page-0", "name", ["Book 0", "Book 1", "Book 2"]),
    ("image-urls", "/image-page", "download_status", ["metadata_only"] * 3),
    ("json-api", "/posts/1", "post_id", [1]),
    ("known-url-discovery", "/phase-b/quotes", "provider", ["urls"]),
])
def test_example_templates_execute_without_searxng(client, source, monkeypatch, example, fixture_path, field, expected):
    monkeypatch.delenv("DATASCRAPER_SEARXNG_URL", raising=False)
    template = json.loads((Path("examples/templates") / f"{example}.json").read_bytes())
    client.post("/api/actor-configs/import", json=template).raise_for_status()
    template["configuration"]["input"].update(start_urls=[source[0] + fixture_path], request_delay=0.2)
    imported = client.post("/api/actor-configs/import", json=template).raise_for_status().json()
    response = client.post("/api/jobs", json={key: imported[key] for key in ("actor_id", "input")})
    job = poll(client, response.raise_for_status().json()["id"])
    assert job["status"] == "COMPLETED", job
    assert [item[field] for item in records(client, job)] == expected


def test_keyword_template_executes_with_optional_searxng(tmp_path, local_searxng, monkeypatch):
    _, endpoint, calls = local_searxng
    template = json.loads(Path("examples/templates/keyword-discovery.json").read_bytes())
    template["configuration"]["input"]["start_urls"] = [endpoint]
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        monkeypatch.delenv("DATASCRAPER_SEARXNG_URL", raising=False)
        assert client.post("/api/actor-configs/import", json=template).status_code == 422
        assert not calls
        monkeypatch.setenv("DATASCRAPER_SEARXNG_URL", endpoint)
        saved = client.post("/api/actor-configs/import", json=template).raise_for_status().json()
        assert not calls
        response = client.post("/api/jobs", json={key: saved[key] for key in ("actor_id", "input")})
        job = poll(client, response.raise_for_status().json()["id"])
        assert job["status"] == "COMPLETED", job
        assert [item["url"] for item in records(client, job)] == ["https://sqlite.org/"]


@pytest.mark.skip(reason="Browser automation is withheld from v1.0.0")
def test_dashboard_collection_and_download(tmp_path, source, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    if not Path("frontend/dist/index.html").is_file():
        pytest.skip("Build the production dashboard before its end-to-end test")
    if Path(".tools/playwright").is_dir():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath(".tools/playwright"))
    app = create_app(tmp_path, fixture_origin=source[1])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started
            with sync_playwright() as playwright, closing(playwright.chromium.launch()) as browser:
                page = browser.new_page(base_url=f"http://127.0.0.1:{port}")
                page.goto("/")
                expect(page.get_by_text("Local backend connected")).to_be_visible()
                page.get_by_role("button", name="New collection").click()
                expect(page.get_by_role("heading", name="Marketplace Adapter Templates")).to_be_visible()
                page.get_by_role("article").filter(has_text="Website Crawler").get_by_role("button").click()
                page.get_by_label("Starting URLs").fill(source[0])
                page.get_by_label("Maximum pages").fill("1")
                page.get_by_label("Configuration name").fill("Fixture crawl")
                page.get_by_role("button", name="Save configuration").click()
                expect(page.get_by_text("Saved configuration Fixture crawl.")).to_be_visible()
                page.get_by_role("button", name="Automation", exact=True).click()
                config_row = page.get_by_role("row").filter(has=page.get_by_role("cell", name="Fixture crawl", exact=True))
                with page.expect_download() as template_download:
                    config_row.get_by_role("button", name="Export template").click()
                template = json.loads(template_download.value.path().read_bytes())
                assert template["configuration"]["name"] == "Fixture crawl"
                template["configuration"]["name"] = "Imported crawl"
                page.get_by_label("Template JSON file").set_input_files({
                    "name": "empty.json", "mimeType": "application/json", "buffer": b"",
                })
                page.get_by_role("button", name="Import template", exact=True).click()
                expect(page.get_by_role("alert")).to_contain_text("valid UTF-8 JSON file")
                page.get_by_label("Template JSON file").set_input_files({
                    "name": "crawl.json", "mimeType": "application/json", "buffer": json.dumps(template).encode(),
                })
                page.get_by_role("button", name="Import template", exact=True).click()
                expect(page.get_by_role("status")).to_have_text("Imported Imported crawl. Open it to review the configuration.")
                imported_row = page.get_by_role("row").filter(has=page.get_by_role("cell", name="Imported crawl", exact=True))
                imported_row.get_by_role("button", name="Duplicate").click()
                expect(page.get_by_role("cell", name="Imported crawl copy", exact=True)).to_be_visible()
                config_row.get_by_role("button", name="Schedule", exact=True).click()
                page.get_by_role("button", name="Create schedule").click()
                expect(page.get_by_role("cell", name="Enabled", exact=True)).to_be_visible()
                page.get_by_role("button", name="Disable", exact=True).click()
                expect(page.get_by_role("cell", name="Disabled", exact=True)).to_be_visible()
                config_row.get_by_role("button", name="Open").click()
                expect(page.get_by_label("Starting URLs")).to_have_value(source[0] + "/")
                page.get_by_role("button", name="Run Actor").click()
                expect(page.locator(".status")).to_have_text("completed", timeout=15000)
                page.get_by_role("button", name="View dataset").click()
                expect(page.get_by_role("cell", name="Shop", exact=True)).to_be_visible()
                with page.expect_download() as download:
                    page.get_by_role("link", name="JSON", exact=True).click()
                assert json.loads(download.value.path().read_bytes())[0]["title"] == "Shop"
                page.get_by_role("button", name="Actors", exact=True).click()
                page.get_by_role("article").filter(has_text="Search and Discovery").get_by_role("button").click()
                page.get_by_label("Starting URLs").fill(source[0] + "/sitemap.xml")
                page.get_by_label("Provider").select_option("sitemap")
                page.get_by_label("Request delay (seconds)").fill("0.2")
                page.get_by_role("button", name="Run Actor").click()
                expect(page.locator(".status")).to_have_text("completed", timeout=15000)
                page.get_by_role("button", name="View dataset").click()
                page.get_by_role("button", name="Use URLs in Marketplace").click()
                expect(page.get_by_label("Starting URLs")).to_have_value(source[0] + "/product")
                expect(page.get_by_label("Starting page type")).to_have_value("detail")
                page.get_by_label("Starting URLs").fill(source[0] + "/market-v2")
                page.get_by_label("Starting page type").select_option("listing")
                page.get_by_label("Template").select_option("mudah")
                page.get_by_label("Maximum pages").fill("6")
                page.get_by_label("Maximum detail requests").fill("1")
                page.get_by_label("Product conditions").select_option("used")
                page.get_by_label("Download image files").select_option("true")
                expect(page.get_by_label("Allow authorized Mudah image CDN")).to_have_value("false")
                page.get_by_label("Maximum images per product").fill("2")
                page.get_by_label("Request delay (seconds)").fill("0.2")
                page.get_by_role("button", name="Run Actor").click()
                expect(page.locator(".status")).to_have_text("completed", timeout=15000)
                expect(page.get_by_text("2 of 2 image downloads succeeded", exact=False)).to_be_visible()
                expect(page.get_by_text("0 complete detail extractions · 1 partial")).to_be_visible()
                expect(page.get_by_text("1 of 1 target records", exact=False)).to_be_visible()
                page.get_by_role("button", name="View dataset").click()
                expect(page.get_by_role("cell", name="Oak study desk", exact=True)).to_be_visible()
                with page.expect_download() as download:
                    page.get_by_role("link", name="Products + images ZIP", exact=True).click()
                with ZipFile(download.value.path()) as archive:
                    assert "records.jsonl" in archive.namelist()
                jobs = page.request.get("/api/jobs").json()
                source_dataset = next(job["dataset_id"] for job in jobs if job["actor_id"] == "marketplace")
                [old] = page.request.get(f"/api/datasets/{source_dataset}/records").json()
                imported = page.request.post("/api/datasets/import?fmt=json&name=Updated%20batch", data=[
                    old | {"price": "62.50", "collected_at": "2099-01-01T00:00:00Z"},
                ])
                assert imported.status == 201, imported.text()
                page.get_by_role("button", name="Back to datasets").click()
                page.get_by_role("checkbox", name="Select Updated batch").check()
                page.get_by_role("checkbox", name="Select Marketplace Adapter Templates").check()
                page.get_by_label("Consolidated dataset name").fill("Dashboard training data")
                page.get_by_role("button", name="Consolidate 2 batches").click()
                expect(page.get_by_role("heading", name="Dashboard training data")).to_be_visible()
                expect(page.get_by_role("cell", name="62.50", exact=True)).to_be_visible()
                page.get_by_text("Export range", exact=True).click()
                page.get_by_label("Maximum records to export").fill("1")
                page.get_by_label("Include files in product ZIP").uncheck()
                with page.expect_download() as download:
                    page.get_by_role("link", name="Products ZIP", exact=True).click()
                with ZipFile(download.value.path()) as archive:
                    assert set(archive.namelist()) == {"manifest.json", "records.jsonl"}
                    assert json.loads(archive.read("records.jsonl"))["price"] == "62.50"
                page.get_by_role("button", name="Settings", exact=True).click()
                page.get_by_label("Request timeout (seconds)").fill("20")
                page.get_by_role("button", name="Save settings").click()
                expect(page.get_by_text("Settings saved.")).to_be_visible()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    assert not thread.is_alive()
