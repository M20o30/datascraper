"""Local REST API for Actors, jobs and datasets."""

import asyncio
import csv
import io
import json
import os
import shutil
from contextlib import asynccontextmanager, closing, suppress
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from typing import Annotated, Literal
from uuid import uuid4

import psutil
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, JsonValue, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .actors import ACTORS, ActorModeError, load_local_actors
from .archive import (
    MAX_UPLOAD,
    InvalidArchive,
    create_backup,
    create_image_archive,
    import_dataset,
    read_backup,
)
from .automation import ActorJobInput, Automation, SavedInput, ScheduleChange, ScheduleInput
from .disk import disk_full, require_space
from .engine import collection_policy
from .jobs import Worker, worker_lock
from .network import DestinationDenied
from .storage import EXPORT_ROWS, Store, dump
from .templates import MAX_TEMPLATE_BYTES, InvalidTemplate, export_template, read_template

LOCAL_ORIGINS = [f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (5173, 8000)]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]
ExportOffset = Annotated[int, Query(ge=0, le=1_000_000)]
ExportLimit = Annotated[int | None, Query(ge=1, le=1_000_000)]
JobStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "PARTIAL", "FAILED", "CANCELLED", "INTERRUPTED", "BLOCKED"]


JobInput = ActorJobInput


class JobView(BaseModel):
    id: str
    dataset_id: str | None
    actor_id: str
    input: dict[str, JsonValue]
    status: JobStatus
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    message: str | None
    end_reason: str | None
    metrics: dict[str, int]
    elapsed_seconds: float
    records_per_second: float
    eta_seconds: float | None


class DatasetView(BaseModel):
    id: str
    job_id: str | None
    name: str
    created_at: datetime
    record_count: int


class Consolidation(BaseModel):
    dataset_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=100)


class ActorView(BaseModel):
    id: str
    name: str
    version: str
    description: str
    modes: list[str]
    sources: list[str]
    verification: str
    origin: Literal["built_in", "custom"]
    requires_datascraper: str


def found(value, kind: str):
    if value is None:
        raise HTTPException(404, f"{kind} not found")
    return value


def safe_cell(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = dump(value)
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        value = "'" + value
    return value


def export_rows(store: Store, dataset_id: str, fmt: str, search: str = "", selected: tuple[str, ...] = (), *,
                offset: int = 0, limit: int = -1):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        params = (dataset_id, search, search, limit, offset)
        yield from format_export_rows(db, params, fmt, selected)


def format_export_rows(db, params, fmt, selected):
    def lines():
        for (record,) in db.execute(EXPORT_ROWS, params):
            if selected:
                row = json.loads(record)
                yield dump({key: row.get(key) for key in selected})
            else:
                yield record

    if fmt == "jsonl":
        yield from (record + "\n" for record in lines())
    elif fmt == "json":
        yield "["
        for index, record in enumerate(lines()):
            yield (",\n" if index else "\n") + record
        yield "\n]\n"
    else:
        columns = selected
        if not columns:
            columns = [row[0] for row in db.execute(
                f"SELECT DISTINCT j.key FROM ({EXPORT_ROWS}) r JOIN json_each(r.data) j ORDER BY j.key LIMIT 4097", params,
            )]
            if len(columns) > 4096:
                raise InvalidArchive("Select columns to export a dataset with more than 4096 fields")
        if columns:
            line = io.StringIO()
            writer = csv.writer(line)
            writer.writerow([safe_cell(column) for column in columns])
            yield line.getvalue()
            for record in lines():
                line.seek(0)
                line.truncate()
                fields = json.loads(record)
                writer.writerow([safe_cell(fields.get(column)) for column in columns])
                yield line.getvalue()


def export_file(store: Store, dataset_id: str, fmt: str, search: str, columns: tuple[str, ...], *,
                offset: int = 0, limit: int = -1, include_images: bool = True) -> Path:
    check_space = partial(require_space, store.root, Automation(store).settings().min_free_disk_mib * 1024**2)
    check_space()
    directory = store.root / "exports"
    directory.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    destination = directory / f"{dataset_id}-{timestamp}-{uuid4().hex[:8]}.{fmt}"
    with NamedTemporaryFile(dir=directory, delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        if fmt == "zip":
            create_image_archive(store, dataset_id, temp_path, search=search, offset=offset, limit=limit,
                                 include_images=include_images, check_space=check_space)
        else:
            with temp_path.open("wb") as file:
                total = next_space_check = 0
                for record in export_rows(store, dataset_id, fmt, search, columns, offset=offset, limit=limit):
                    data = record.encode()
                    total += len(data)
                    if total > 8 * 1024**3:
                        raise InvalidArchive("Export exceeded 8 GiB. Select a smaller record range.")
                    if total >= next_space_check:
                        check_space(len(data))
                        next_space_check = total + 8 * 1024**2
                    file.write(data)
        check_space()
        temp_path.replace(destination)
        try:
            store.record_export(dataset_id, fmt, destination)
        except Exception:
            destination.unlink(missing_ok=True)
            raise
        return destination
    finally:
        temp_path.unlink(missing_ok=True)


@asynccontextmanager
async def upload(request: Request, *, max_bytes: int = MAX_UPLOAD):
    with SpooledTemporaryFile(max_size=1024 * 1024) as file:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_bytes:
                limit = f"{max_bytes // (1024 * 1024)} MiB" if max_bytes >= 1024 * 1024 else f"{max_bytes // 1024} KiB"
                raise HTTPException(413, f"Upload exceeds the {limit} limit")
            await run_in_threadpool(file.write, chunk)
        await run_in_threadpool(file.seek, 0)
        yield file


def create_app(root: Path, *, fixture_origin: tuple[str, str, int] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with worker_lock(root):
            store = Store(root)
            store.reconcile()
            worker = Worker(store, fixture_origin)
            automation = Automation(store)
            app.state.store, app.state.worker = store, worker
            app.state.automation = automation
            task = asyncio.create_task(worker.run())
            scheduler = asyncio.create_task(automation.run(worker.wake))
            try:
                yield
            finally:
                scheduler.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler
                await worker.stop(task)

    app = FastAPI(title="DataScraper", version=__version__, lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=LOCAL_ORIGINS, allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                       allow_headers=["Content-Type"])
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_browser_policy(request: Request, call_next):
        origin = request.headers.get("origin")
        same_origin = f"{request.scope['scheme']}://{request.headers.get('host', '')}"
        mutation = request.method in {"POST", "PATCH", "PUT", "DELETE"}
        if mutation and ((origin and origin != same_origin and origin not in LOCAL_ORIGINS)
                         or (not origin and request.headers.get("sec-fetch-site") == "cross-site")):
            response = JSONResponse({"detail": "Untrusted request origin"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.scope["path"].startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": app.version}

    @app.get("/api/actors", response_model=list[ActorView])
    def list_actors():
        return [actor.metadata() for actor in ACTORS.values()]

    @app.get("/api/actors/{actor_id}", response_model=ActorView)
    def actor_details(actor_id: str):
        return found(ACTORS.get(actor_id), "Actor").metadata()

    @app.get("/api/actors/{actor_id}/schema")
    def actor_schema(actor_id: str):
        actor = found(ACTORS.get(actor_id), "Actor")
        return {"input": actor.model.model_json_schema(),
                "output": actor.output.model_json_schema() if actor.output else {"type": "object"}}

    def checked_input(body: JobInput):
        actor = found(ACTORS.get(body.actor_id), "Actor")
        try:
            config = actor.validate_input(body.input)
            policy = collection_policy(actor, config, fixture_origin)
            for url in config.seed_urls():
                policy.validate(url)
        except ValidationError as exc:
            details = [f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()]
            raise HTTPException(422, details) from None
        except (ActorModeError, DestinationDenied) as exc:
            raise HTTPException(422, str(exc)) from None
        return actor, config.model_dump(mode="json")

    def queue_job(body: JobInput, *, preview: bool = False):
        actor, config = checked_input(body)
        name = body.dataset_name or actor.name
        if preview:
            config.update(max_pages=min(config["max_pages"], 3), max_records=min(config["max_records"], 5),
                          max_requests=min(config["max_requests"] or 3, 3))
            name = f"{name[:90]} preview"
        store = app.state.store
        job = store.create_job(actor.id, config, name)
        app.state.worker.wake.set()
        return store.job(job)

    @app.post("/api/jobs", status_code=202, response_model=JobView)
    async def create_job(body: JobInput):
        return queue_job(body)

    @app.post("/api/jobs/preview", status_code=202, response_model=JobView)
    async def preview_job(body: JobInput):
        return queue_job(body, preview=True)

    @app.get("/api/jobs", response_model=list[JobView])
    def list_jobs(limit: Limit = 50, offset: Offset = 0):
        return app.state.store.jobs(limit, offset)

    @app.get("/api/jobs/{job_id}", response_model=JobView)
    def job_details(job_id: str):
        return found(app.state.store.job(job_id), "Job")

    @app.post("/api/jobs/{job_id}/cancel", response_model=JobView)
    async def cancel(job_id: str):
        job_details(job_id)
        if not app.state.worker.cancel(job_id):
            raise HTTPException(409, "Only queued and running jobs can be cancelled")
        return job_details(job_id)

    @app.post("/api/jobs/{job_id}/resume", status_code=202, response_model=JobView)
    async def resume(job_id: str):
        job = job_details(job_id)
        found(app.state.store.dataset(job["dataset_id"]), "Dataset")
        if job["actor_id"] not in ACTORS:
            raise HTTPException(409, "Enable this job's Actor before resuming")
        changed = app.state.store.transition(job_id, ("INTERRUPTED", "CANCELLED"), "QUEUED", "Job queued for resume")
        if not changed:
            raise HTTPException(409, "Only interrupted or cancelled jobs can be resumed")
        app.state.worker.wake.set()
        return job_details(job_id)

    @app.get("/api/jobs/{job_id}/logs")
    def logs(job_id: str, after: Offset = 0, limit: Limit = 100):
        job_details(job_id)
        return app.state.store.logs(job_id, after, limit)

    @app.post("/api/jobs/{job_id}/retry", status_code=202, response_model=JobView)
    async def retry_job(job_id: str):
        job = job_details(job_id)
        if job["status"] not in {"FAILED", "PARTIAL"}:
            raise HTTPException(409, "Only failed or partial jobs can be retried")
        dataset = app.state.store.dataset(job["dataset_id"]) if job["dataset_id"] else None
        name = dataset["name"] if dataset else job["actor_id"]
        return queue_job(JobInput(actor_id=job["actor_id"], input=job["input"], dataset_name=f"{name[:90]} retry"))

    @app.get("/api/actor-configs")
    def list_configs(limit: Limit = 50, offset: Offset = 0):
        return app.state.automation.list_inputs(limit, offset)

    @app.get("/api/actor-configs/{identifier}")
    def get_config(identifier: str):
        return found(app.state.automation.get_input(identifier), "Actor configuration")

    @app.get("/api/actor-configs/{identifier}/export")
    def download_config(identifier: str):
        try:
            data = export_template(get_config(identifier))
        except InvalidTemplate as exc:
            raise HTTPException(422, str(exc)) from None
        return Response(data, media_type="application/json", headers={
            "Content-Disposition": 'attachment; filename="actor-template.json"',
            "Cache-Control": "no-store",
        })

    @app.post("/api/actor-configs", status_code=201)
    def save_config(body: SavedInput):
        _, config = checked_input(body)
        return app.state.automation.save_input(body, config)

    @app.post("/api/actor-configs/import", status_code=201)
    async def import_config(request: Request):
        try:
            async with upload(request, max_bytes=MAX_TEMPLATE_BYTES) as source:
                body = read_template(source.read())
        except InvalidTemplate as exc:
            raise HTTPException(422, str(exc)) from None
        return await run_in_threadpool(save_config, body)

    @app.put("/api/actor-configs/{identifier}")
    def update_config(identifier: str, body: SavedInput):
        _, config = checked_input(body)
        return found(app.state.automation.save_input(body, config, identifier=identifier), "Actor configuration")

    @app.delete("/api/actor-configs/{identifier}", status_code=204)
    def delete_config(identifier: str):
        if not app.state.automation.remove_input(identifier):
            raise HTTPException(404, "Actor configuration not found")

    @app.get("/api/schedules")
    def list_schedules(limit: Limit = 50, offset: Offset = 0):
        return app.state.automation.list_inputs(limit, offset, schedules=True)

    @app.post("/api/schedules", status_code=201)
    def schedule(body: ScheduleInput):
        _, config = checked_input(body)
        return app.state.automation.create_schedule(body, config)

    @app.patch("/api/schedules/{identifier}")
    def enable_schedule(identifier: str, change: ScheduleChange):
        return found(app.state.automation.set_enabled(identifier, change.enabled), "Schedule")

    @app.delete("/api/schedules/{identifier}", status_code=204)
    def delete_schedule(identifier: str):
        if not app.state.automation.remove_input(identifier, schedules=True):
            raise HTTPException(404, "Schedule not found")

    @app.get("/api/settings")
    def settings():
        return app.state.automation.settings().model_dump() | {
            "storage_directory": str(root.resolve()), "worker_limit": 1,
            "upstream_proxy_configured": bool(os.environ.get("DATASCRAPER_UPSTREAM_PROXY")),
        }

    @app.patch("/api/settings")
    def update_settings(changes: dict[str, JsonValue]):
        try:
            app.state.automation.update_settings(changes)
        except ValidationError as exc:
            details = [f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()]
            raise HTTPException(422, details) from None
        return settings()

    @app.get("/api/datasets", response_model=list[DatasetView])
    def list_datasets(limit: Limit = 50, offset: Offset = 0):
        return app.state.store.datasets(limit, offset)

    @app.post("/api/datasets/consolidate", status_code=201, response_model=DatasetView)
    def consolidate_datasets(body: Consolidation):
        if len(set(body.dataset_ids)) != len(body.dataset_ids):
            raise HTTPException(422, "Select distinct datasets")
        store = app.state.store
        check_space = partial(require_space, store.root, app.state.automation.settings().min_free_disk_mib * 1024**2)
        try:
            dataset_id = store.consolidate(body.dataset_ids, body.name, check_space)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:
            if disk_full(exc):
                raise HTTPException(507, "Free disk space before consolidating batches") from None
            raise
        return found(store.dataset(dataset_id), "Dataset")

    @app.get("/api/datasets/{dataset_id}", response_model=DatasetView)
    def dataset_details(dataset_id: str):
        return found(app.state.store.dataset(dataset_id), "Dataset")

    @app.get("/api/datasets/{dataset_id}/records", response_model=list[dict[str, JsonValue]])
    def dataset_records(dataset_id: str, limit: Limit = 50, offset: Offset = 0,
                        search: Annotated[str, Query(max_length=200)] = ""):
        dataset_details(dataset_id)
        return app.state.store.records(dataset_id, limit, offset, search)

    @app.get("/api/datasets/{dataset_id}/discovered-urls", response_model=list[str])
    def discovered_urls(dataset_id: str, offset: Offset = 0, search: Annotated[str, Query(max_length=200)] = ""):
        dataset_details(dataset_id)
        return app.state.store.discovered_urls(dataset_id, 100, offset, search)

    @app.get("/api/datasets/{dataset_id}/export/{fmt}")
    def export(dataset_id: str, fmt: Literal["json", "csv", "jsonl", "zip"],
               search: Annotated[str, Query(max_length=200)] = "", columns: Annotated[str, Query(max_length=4096)] = "",
               offset: ExportOffset = 0, limit: ExportLimit = None, include_images: bool = True):
        dataset_details(dataset_id)
        if len(dataset_id) != 32 or any(char not in "0123456789abcdef" for char in dataset_id):
            raise HTTPException(400, "Invalid dataset ID")
        mime = {"json": "application/json", "jsonl": "application/x-ndjson", "csv": "text/csv", "zip": "application/zip"}[fmt]
        selected = tuple(dict.fromkeys(column.strip() for column in columns.split(",") if column.strip()))
        if len(selected) > 200 or any(len(column) > 200 for column in selected):
            raise HTTPException(422, "Invalid column selection")
        try:
            path = export_file(app.state.store, dataset_id, fmt, search, selected,
                               offset=offset, limit=limit if limit is not None else -1, include_images=include_images)
        except InvalidArchive as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:
            if disk_full(exc):
                raise HTTPException(507, "Free disk space before exporting") from None
            raise
        return FileResponse(path, filename=path.name, media_type=mime)

    @app.post("/api/datasets/{dataset_id}/backup")
    def backup(dataset_id: str, include_images: bool = False):
        dataset_details(dataset_id)
        try:
            path, _ = create_backup(app.state.store, dataset_id, include_images)
        except InvalidArchive as exc:
            raise HTTPException(422, str(exc)) from None
        return FileResponse(path, filename=path.name, media_type="application/zip")

    @app.get("/api/datasets/{dataset_id}/quality")
    def quality(dataset_id: str):
        dataset_details(dataset_id)
        return app.state.store.dataset_quality(dataset_id)

    @app.get("/api/datasets/{dataset_id}/exports")
    def export_history(dataset_id: str, limit: Limit = 50, offset: Offset = 0):
        dataset_details(dataset_id)
        return app.state.store.exports(dataset_id, limit, offset)

    @app.delete("/api/datasets/{dataset_id}", status_code=204)
    def delete_dataset(dataset_id: str, confirmation: str):
        if confirmation != dataset_id:
            raise HTTPException(422, "Dataset ID confirmation did not match")
        status = app.state.store.delete_dataset(dataset_id)
        if status == "missing":
            raise HTTPException(404, "Dataset not found")
        if status == "active":
            raise HTTPException(409, "This dataset belongs to a queued, running or interrupted job")

    @app.post("/api/datasets/verify")
    async def verify(request: Request):
        try:
            async with upload(request) as file:
                manifest, _ = await run_in_threadpool(read_backup, file)
        except InvalidArchive as exc:
            raise HTTPException(422, str(exc)) from None
        return manifest

    @app.post("/api/datasets/restore", response_model=DatasetView, status_code=201)
    async def restore(request: Request, name: Annotated[str | None, Query(min_length=1, max_length=100)] = None):
        try:
            async with upload(request) as file:
                _, dataset_id = await run_in_threadpool(read_backup, file, app.state.store, name)
        except InvalidArchive as exc:
            raise HTTPException(422, str(exc)) from None
        return dataset_details(dataset_id)

    @app.post("/api/datasets/import", response_model=DatasetView, status_code=201)
    async def import_file(request: Request, fmt: Literal["json", "jsonl", "csv", "zip"],
                          name: Annotated[str, Query(min_length=1, max_length=100)] = "Imported dataset"):
        try:
            async with upload(request) as file:
                if fmt == "zip":
                    _, dataset_id = await run_in_threadpool(read_backup, file, app.state.store, name)
                else:
                    dataset_id = await run_in_threadpool(import_dataset, app.state.store, file, fmt, name)
        except InvalidArchive as exc:
            raise HTTPException(422, str(exc)) from None
        return dataset_details(dataset_id)

    @app.get("/api/system/metrics")
    def metrics():
        disk = shutil.disk_usage(root)
        return {"cpu_percent": psutil.cpu_percent(interval=0.1), "memory_percent": psutil.virtual_memory().percent,
                "disk_percent": round(100 * disk.used / disk.total, 2),
                "jobs": {entry["status"]: entry["total"] for entry in app.state.store.query(
                    "SELECT status, count(*) AS total FROM jobs GROUP BY status")},
                "actors": len(ACTORS), "records": app.state.store.query(
                    "SELECT coalesce(sum(record_count),0) AS total FROM datasets WHERE visible=1"
                )[0]["total"]}

    dashboard = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if dashboard.is_dir():
        app.mount("/", StaticFiles(directory=dashboard, html=True), name="dashboard")
    return app


load_local_actors()
app = create_app(Path(os.environ.get("DATASCRAPER_STORAGE", "storage")))
