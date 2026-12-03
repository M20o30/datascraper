"""Benchmark synthetic product storage, recovery, deduplication and export without network requests."""

import argparse
import base64
import hashlib
import json
import time
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event, Thread
from zipfile import ZipFile
from zlib import crc32

import psutil

from datascraper.actor_core import CrawlTarget, Extraction
from datascraper.api import export_file
from datascraper.images import save_image
from datascraper.products import ProductInput
from datascraper.storage import Store

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aQ1sAAAAASUVORK5CYII=")
BATCH_SIZE = 100


def synthetic_assets(root: Path) -> list[dict]:
    random = Random(0)
    result = []
    for index in range(16):
        content = b"teSt" + random.randbytes(32 * 1024)
        chunk = (len(content) - 4).to_bytes(4, "big") + content + crc32(content).to_bytes(4, "big")
        asset = save_image(root, PNG[:-12] + chunk + PNG[-12:], "image/png", 128 * 1024)
        result.append(asset | {"image_url": f"https://example.com/image/{index}.png", "download_status": "downloaded"})
    return result


def product(index: int, assets: list[dict], *, updated: bool = False) -> tuple[str, dict]:
    url = f"https://example.com/product/{index}"
    image = assets[index % len(assets)] | {"source_url": url}
    return f"example.com#{index}", {
        "source_id": str(index), "source_website": "example.com", "name": f"Synthetic used desk {index}",
        "source_url": url, "canonical_url": url, "detail_source_url": url, "detail_status": "enriched",
        "price": "29.50" if updated else "32.00", "currency": "MYR", "price_type": "advertised_listing",
        "condition_group": "used", "category": "Furniture", "subcategory": "Desks", "location": "Skudai, Johor",
        "description": "Synthetic test furniture with a laminate top, four adjustable legs, and light surface wear.",
        "collected_at": "2026-01-02T00:00:00Z" if updated else "2026-01-01T00:00:00Z",
        "image_urls": [image["image_url"]], "images": [image],
    }


def verify_zip(path: Path, records: int) -> None:
    with ZipFile(path) as archive:
        with archive.open("records.jsonl") as rows:
            assert sum(1 for _ in rows) == records
        hashes = json.loads(archive.read("manifest.json"))["sha256"]
        assert len(hashes) == 16
        for name, expected in hashes.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected


def benchmark(size: int, directory: Path | None = None) -> dict:
    with TemporaryDirectory(prefix="datascraper-benchmark-", dir=directory) as directory_name:
        root = Path(directory_name)
        store = Store(root)
        assets = synthetic_assets(root)
        config = ProductInput(start_urls=["https://example.com/"], max_pages=500_000, max_requests=500_000, max_records=size)
        job = store.create_job("product", config.model_dump(mode="json"), f"Synthetic {size}")
        assert store.claim() == job
        dataset = store.job(job)["dataset_id"]
        batches = list(range(0, size, BATCH_SIZE))
        page = "https://example.com/?offset="
        store.save_frontier(job, [CrawlTarget(f"{page}{offset}", 0, "listing") for offset in batches])
        process = psutil.Process()
        stop = Event()
        peak = process.memory_info().rss

        def sample():
            nonlocal peak
            while not stop.wait(0.005):
                peak = max(peak, process.memory_info().rss)

        monitor = Thread(target=sample)
        monitor.start()
        cpu_start = sum(process.cpu_times()[:2])
        started = time.perf_counter()
        recovery_seconds = 0.0
        exports = {}
        try:
            for position, offset in enumerate(batches):
                if position == len(batches) // 2:
                    recovery_start = time.perf_counter()
                    # Reopen with a persisted RUNNING state, as after a process restart.
                    store = Store(root)
                    store.reconcile()
                    assert store.job(job)["status"] == "INTERRUPTED"
                    assert store.job(job)["metrics"]["unique_records"] == offset
                    assert store.pending_frontier(job, 1)[0]["url"] == f"{page}{offset}"
                    assert store.transition(job, ("INTERRUPTED",), "QUEUED", "Benchmark resumed")
                    assert store.claim() == job
                    already_saved = product(offset - 1, assets)
                    store.save_page(job, dataset, f"{page}{offset - BATCH_SIZE}", Extraction([already_saved], []), 0, config)
                    assert store.job(job)["metrics"]["unique_records"] == offset
                    recovery_seconds = time.perf_counter() - recovery_start
                rows = [product(index, assets) for index in range(offset, min(offset + BATCH_SIZE, size))]
                store.save_page(job, dataset, f"{page}{offset}", Extraction([rows[0], *rows], []), 0, config)
            storage_seconds = time.perf_counter() - started - recovery_seconds
            storage_cpu = sum(process.cpu_times()[:2]) - cpu_start
            metrics = store.metrics(job)
            assert metrics["unique_records"] == size and metrics["duplicate_records"] == len(batches)
            assert not store.pending_frontier(job, 1)
            store.transition(job, ("RUNNING",), "COMPLETED", "Benchmark finished")
            sqlite_bytes = store.database.stat().st_size

            updates = store.create_job("product", config.model_dump(mode="json"), "Synthetic updates")
            assert store.claim() == updates
            update_dataset = store.job(updates)["dataset_id"]
            changed = min(1000, size // 10)
            for offset in range(0, changed, BATCH_SIZE):
                rows = [product(index, assets, updated=True) for index in range(offset, min(offset + BATCH_SIZE, changed))]
                store.save_page(updates, update_dataset, f"{page}{offset}", Extraction(rows, []), 0, config)
            store.transition(updates, ("RUNNING",), "COMPLETED", "Benchmark updates finished")
            consolidate_started = time.perf_counter()
            consolidated = store.consolidate([dataset, update_dataset], "Synthetic training snapshot", lambda: None)
            consolidate_seconds = time.perf_counter() - consolidate_started
            assert store.dataset(consolidated)["record_count"] == size
            assert store.records(consolidated, 1, 0)[0]["price"] == "29.50"
            assert store.records(dataset, 1, 0)[0]["price"] == "32.00"
            for mode in ("csv", "json", "jsonl", "zip"):
                export_started = time.perf_counter()
                path = export_file(store, consolidated, mode, "", ())
                exports[mode] = {"seconds": round(time.perf_counter() - export_started, 3), "bytes": path.stat().st_size}
                if mode == "zip":
                    verify_zip(path, size)
        finally:
            stop.set()
            monitor.join()
        return {
            "workload": "synthetic", "records": size, "storage_seconds": round(storage_seconds, 3),
            "records_per_second": round(size / storage_seconds, 1),
            "storage_cpu_percent_one_core": round(100 * storage_cpu / storage_seconds, 1),
            "peak_rss_mib": round(peak / 1024**2, 1), "sqlite_bytes_before_consolidation": sqlite_bytes,
            "duplicates_suppressed": metrics["duplicate_records"], "updates_consolidated": changed,
            "recovery_seconds": round(recovery_seconds, 3), "consolidation_seconds": round(consolidate_seconds, 3),
            "exports": exports,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10_000, 100_000])
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    for size in args.sizes:
        if not 2 * BATCH_SIZE <= size <= 100_000:
            parser.error("Choose sizes from 200 through 100,000")
        print(json.dumps(benchmark(size, args.directory)), flush=True)
