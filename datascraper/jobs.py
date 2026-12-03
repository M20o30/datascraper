"""Single-process worker and job state transitions."""

import asyncio
import os
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from .actor_core import CrawlTarget
from .actors import ACTORS, ActorModeError
from .automation import Automation
from .disk import disk_full, require_space
from .engine import CrawlState, run_actor
from .products import ProductInput
from .storage import Store

CRAWL_WINDOW = 512


@contextmanager
def worker_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "worker.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("A DataScraper worker already holds this storage directory") from exc
        yield


class Worker:
    def __init__(self, store: Store, fixture_origin=None):
        self.store = store
        self.fixture_origin = fixture_origin
        self.wake = asyncio.Event()
        self.active: tuple[str, asyncio.Task] | None = None
        self.closing = False

    async def run(self):
        while not self.closing:
            self.wake.clear()
            job = self.store.claim()
            if job is None:
                await self.wake.wait()
                continue
            task = asyncio.create_task(self.execute(job))
            self.active = job, task
            try:
                await task
            except asyncio.CancelledError:
                if self.closing:
                    self.store.transition(job, ("RUNNING",), "INTERRUPTED", "Worker stopped during collection")
            finally:
                self.active = None

    async def execute(self, job_id: str):
        job = self.store.job(job_id)
        try:
            actor = ACTORS.get(job["actor_id"])
            if actor is None:
                self.store.transition(job_id, ("RUNNING",), "FAILED",
                                      "This job's Actor is unavailable. Check the installed modules.", "actor_unavailable")
                return
            try:
                config = actor.validate_input(job["input"])
            except (ValidationError, ActorModeError):
                self.store.transition(job_id, ("RUNNING",), "FAILED",
                                      "The current Actor rejected the stored inputs. Check the Actor version and input schema.",
                                      "invalid_actor_input")
                return
            metrics = job["metrics"]
            settings = Automation(self.store).settings()
            check_space = partial(require_space, self.store.root, settings.min_free_disk_mib * 1024 * 1024)
            check_space()
            capacity = settings.browser_concurrency_limit if config.mode == "browser" else settings.http_concurrency_limit
            config = config.model_copy(update={"concurrency": min(config.concurrency, capacity),
                                               "request_delay": max(config.request_delay, settings.request_delay_minimum)})
            product = isinstance(config, ProductInput)
            dataset = job["dataset_id"]
            if not self.store.frontier_counts(job_id):
                stage = config.start_url_type if product and config.start_url_type != "auto" else "page"
                limit = getattr(config, f"max_{stage}_requests", None) or config.request_budget
                self.store.save_frontier(job_id, [CrawlTarget(url, 0, stage)
                                                 for url in config.seed_urls()[:min(config.request_budget, limit)]])
            if product and config.download_images and metrics["unique_records"]:
                self.store.seed_job_image_hashes(job_id, dataset)
            queue_root = self.store.root / "crawlee"
            queue_root.mkdir(exist_ok=True)
            state = CrawlState(self.store, job_id, CRAWL_WINDOW)
            options = {
                "fixture_origin": self.fixture_origin, "timeout_seconds": settings.request_timeout_seconds,
                "asset_root": self.store.root, "state": state, "check_space": check_space,
            }
            save = partial(self.save, job_id, dataset, config)
            fail = partial(self.store.record_failure, job_id)
            rate_limited = False
            while metrics["unique_records"] < config.max_records and metrics["pages_visited"] < config.max_pages:
                remaining = min(CRAWL_WINDOW, config.request_budget - metrics["requests_completed"])
                if remaining <= 0 or not (frontier := self.store.pending_frontier(job_id, remaining)):
                    break
                check_space()
                with TemporaryDirectory(prefix="run-", dir=queue_root, ignore_cleanup_errors=True) as work:
                    rate_limited = await run_actor(actor, config, Path(work), save, fail,
                                                   pages_remaining=remaining, frontier=frontier, **options)
                updated = self.store.metrics(job_id)
                if rate_limited or updated["requests_completed"] <= metrics["requests_completed"]:
                    break
                metrics = updated
            if product and not rate_limited and metrics["unique_records"] < config.max_records:
                with TemporaryDirectory(prefix="run-", dir=queue_root, ignore_cleanup_errors=True) as work:
                    await run_actor(actor, config, Path(work), save, fail, pages_remaining=0, frontier=[],
                                    save_fallback=partial(self.save_fallback, job_id, dataset, config),
                                    fallback_candidates=partial(self.store.listing_fallbacks, job_id), **options)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - isolate a failed job from the local worker
            if disk_full(exc):
                self.store.transition(job_id, ("RUNNING",), "INTERRUPTED",
                                      "Free disk space reached the reserve. Free space before resuming.", "disk_space")
            else:
                self.store.transition(job_id, ("RUNNING",), "FAILED", f"Collection error ({type(exc).__name__})", "error")
            return
        metrics = self.store.metrics(job_id)
        if metrics["unique_records"] >= config.max_records:
            reason, explanation = "record_limit", "Record limit reached"
        elif metrics["request_budget_skips"] or self.store.pending_frontier(job_id, 1):
            if metrics["pages_visited"] >= config.max_pages:
                reason, explanation = "page_limit", "Page limit reached"
            elif metrics["requests_completed"] >= config.request_budget:
                reason, explanation = "request_limit", "Request limit reached"
            else:
                reason, explanation = "source_exhausted", "Sources exhausted"
        elif metrics["listing_limit_skips"]:
            reason, explanation = "listing_limit", "Listing request limit reached"
        elif metrics["detail_limit_skips"]:
            reason, explanation = "detail_limit", "Detail request limit reached"
        else:
            reason, explanation = "source_exhausted", "Sources exhausted"
        invalid = metrics["invalid_records"]
        missing = metrics["pages_without_products"]
        filtered = metrics["filtered_records"]
        diagnostics = []
        if invalid:
            diagnostics.append(f"{invalid} product candidates failed validation" if product
                               else f"Source record validation failed ({invalid})")
        if missing:
            diagnostics.append(f"{missing} pages had no product information")
        if filtered:
            diagnostics.append(f"{filtered} records did not match the filters")
        if metrics["detail_request_failures"]:
            diagnostics.append(f"{metrics['detail_request_failures']} detail requests failed or were blocked")
        if metrics["listing_pagination_mismatch"]:
            diagnostics.append("The marketplace returned a different listing page than requested")
        if metrics["detail_extraction_failures"]:
            diagnostics.append(f"{metrics['detail_extraction_failures']} detail pages lacked extractable product data")
        if metrics["details_partial"]:
            diagnostics.append(f"{metrics['details_partial']} detail extractions were partial")
        if metrics["fallback_records"]:
            diagnostics.append(f"{metrics['fallback_records']} records saved from listings without detail enrichment")
        if metrics["image_download_failures"]:
            diagnostics.append(f"{metrics['image_download_failures']} image downloads failed or were blocked")
        if metrics["unique_records"]:
            status = "PARTIAL" if metrics["blocked_requests"] or metrics["failed_requests"] else "COMPLETED"
            message = f"{explanation}. Saved {metrics['unique_records']} unique records."
        elif metrics["blocked_requests"]:
            status, message = "BLOCKED", "Access restrictions prevented collection"
            reason = "blocked"
        elif metrics["failed_requests"]:
            status, message = "FAILED", "Source requests failed"
            reason = "request_errors"
        elif metrics["not_modified_pages"] and metrics["not_modified_pages"] == metrics["pages_visited"]:
            status, reason = "COMPLETED", "not_modified"
            message = "The source returned HTTP 304. No new records were collected."
        else:
            status, message = "FAILED", f"{explanation}. No matching records were collected."
        if diagnostics:
            message = f"{message.rstrip('.')}. {', '.join(diagnostics)}."
        self.store.transition(job_id, ("RUNNING",), status, message, reason)

    def save(self, job, dataset, config, url, extraction, retries, requests):
        return self.store.save_page(job, dataset, url, extraction, retries, config, requests)

    def save_fallback(self, job, dataset, config, url, extraction):
        return self.store.save_fallback(job, dataset, url, extraction, config)

    def cancel(self, job_id: str) -> bool:
        changed = self.store.transition(job_id, ("QUEUED", "RUNNING"), "CANCELLED", "Collection cancelled")
        if changed and self.active and self.active[0] == job_id:
            self.active[1].cancel()
        return changed

    async def stop(self, task):
        self.closing = True
        self.wake.set()
        if self.active:
            self.store.transition(self.active[0], ("RUNNING",), "INTERRUPTED", "Worker stopped during collection")
            self.active[1].cancel()
        with suppress(asyncio.CancelledError):
            await task
