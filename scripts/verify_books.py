"""Optional live verification through the built dashboard against Books to Scrape."""

import argparse
import csv
import json
import os
import socket
import time
from contextlib import closing
from pathlib import Path
from threading import Thread
from uuid import uuid4

import uvicorn
from playwright.sync_api import expect, sync_playwright

from datascraper.api import create_app


def verify(port: int, root: Path, existing: bool) -> dict:
    with sync_playwright() as driver, closing(driver.chromium.launch()) as browser:
        page = browser.new_page(base_url=f"http://127.0.0.1:{port}")
        page.goto("/")
        expect(page.get_by_text("Local backend connected")).to_be_visible()
        if existing:
            [job] = page.request.get("/api/jobs").json()
            page.get_by_role("button", name="Datasets", exact=True).click()
            page.get_by_role("button", name="First_Product_Test", exact=True).click()
        else:
            job = collect(page)
        assert job["metrics"]["unique_records"] == 50 and job["end_reason"] == "record_limit", job
        expect(page.get_by_role("heading", name="First_Product_Test")).to_be_visible()
        return inspect_downloads(page, root, job)


def collect(page):
    page.get_by_role("button", name="New collection").click()
    page.get_by_role("article").filter(has_text="Product Scraper").get_by_role("button").click()
    for label, value in (
        ("Dataset name", "First_Product_Test"),
        ("Starting URLs", "https://books.toscrape.com/"),
        ("Allowed domains", "books.toscrape.com"),
        ("Maximum pages", "60"),
        ("Crawl depth", "2"),
        ("Maximum unique records", "50"),
        ("Request delay (seconds)", "1"),
        ("Page concurrency", "1"),
    ):
        page.get_by_label(label, exact=False).fill(value)
    page.get_by_label("Execution mode").select_option("http")
    with page.expect_response(
        lambda response: response.url.endswith("/api/jobs") and response.status == 202
    ) as created:
        page.get_by_role("button", name="Run Actor").click()
    job_id = created.value.json()["id"]
    expect(page.locator(".status")).to_have_text("completed", timeout=150_000)
    job = page.request.get(f"/api/jobs/{job_id}").json()
    page.get_by_role("button", name="View dataset").click()
    return job


def inspect_downloads(page, root: Path, job: dict) -> dict:
    location = root / "verified-exports"
    location.mkdir(exist_ok=True)
    for fmt in ("json", "csv"):
        with page.expect_download() as download:
            page.get_by_role("link", name=fmt.upper(), exact=True).click()
        download.value.save_as(location / f"First_Product_Test.{fmt}")
    records = json.loads((location / "First_Product_Test.json").read_text(encoding="utf-8"))
    with (location / "First_Product_Test.csv").open(encoding="utf-8", newline="") as entries:
        csv_records = list(csv.DictReader(entries))
    assert len(records) == len(csv_records) == len({row["source_id"] for row in records}) == 50
    for row, exported in zip(records, csv_records, strict=True):
        assert row["name"] and row["price"] and row["currency"] == "GBP" and row["image_urls"], row
        assert row["source_url"].startswith("https://books.toscrape.com/catalogue/")
        assert all(url.startswith("https://books.toscrape.com/") for url in row["image_urls"])
        for key in ("name", "price", "currency", "source_id", "description"):
            assert (row[key] or "") == exported[key], key
        assert row["image_urls"] == json.loads(exported["image_urls"])
    assert any(row["description"] for row in records)
    return {
        "job": job,
        "exports": str(location),
        "descriptions": sum(bool(row["description"]) for row in records),
        "sample": [
            {key: row[key] for key in ("name", "price", "currency", "description", "image_urls")}
            for row in records[:3]
        ],
    }


def main():
    argument = argparse.ArgumentParser(description=__doc__)
    argument.add_argument("--existing", type=Path, help="Verify downloads from an earlier isolated Books run")
    existing = argument.parse_args().existing
    browser_path = Path(".tools/playwright").resolve()
    if browser_path.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browser_path))
    if not Path("frontend/dist/index.html").is_file():
        raise RuntimeError("Build the production frontend before verification")
    root = existing.resolve() if existing else Path(".tools") / f"books-live-{uuid4().hex[:10]}"
    if existing and (
        root.parent != Path(".tools").resolve()
        or not root.name.startswith("books-live-")
        or not (root / "datascraper.sqlite3").is_file()
    ):
        raise ValueError("Expected an isolated Books verification directory under .tools")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(root), log_level="warning", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Verification server did not start")
            result = verify(port, root, bool(existing))
            result["sample"] = [
                row | {"description": (row["description"] or "")[:100]} for row in result["sample"]
            ]
            print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
