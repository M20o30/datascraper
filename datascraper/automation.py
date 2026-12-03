"""Durable schedules, saved Actor inputs and application settings."""

import asyncio
import json
import time
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from .storage import Store, dump, now


class ActorJobInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str = Field(min_length=1, max_length=30)
    input: dict[str, JsonValue]
    dataset_name: str | None = Field(default=None, min_length=1, max_length=100)


class SavedInput(ActorJobInput):
    name: str = Field(min_length=1, max_length=100)


class ScheduleInput(SavedInput):
    interval_seconds: int = Field(3600, ge=60, le=365 * 86400)
    first_run_at: AwareDatetime | None = None


class ScheduleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    http_concurrency_limit: int = Field(4, ge=1, le=4)
    browser_concurrency_limit: int = Field(2, ge=1, le=4)
    request_timeout_seconds: int = Field(30, ge=5, le=120)
    request_delay_minimum: float = Field(0.2, ge=0.2, le=60)
    log_entries_per_job: int = Field(500, ge=50, le=2000)
    min_free_disk_mib: int = Field(256, ge=64, le=32768)


class Automation:
    def __init__(self, store: Store):
        self.store = store

    def list_inputs(self, limit: int, offset: int, *, schedules: bool = False) -> list[dict]:
        table = "schedules" if schedules else "saved_inputs"
        rows = self.store.query(f"SELECT * FROM {table} ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))
        return [row | {"input": json.loads(row["input"])} for row in rows]

    def get_input(self, identifier: str, *, schedules: bool = False) -> dict | None:
        table = "schedules" if schedules else "saved_inputs"
        rows = self.store.query(f"SELECT * FROM {table} WHERE id=?", (identifier,))
        return rows[0] | {"input": json.loads(rows[0]["input"])} if rows else None

    def save_input(self, body: SavedInput, config: dict, *, identifier: str | None = None) -> dict | None:
        with self.store.write() as db:
            values = (body.name, body.actor_id, dump(config), body.dataset_name)
            if identifier:
                changed = db.execute("UPDATE saved_inputs SET name=?, actor_id=?, input=?, dataset_name=?, updated_at=? "
                                     "WHERE id=?", (*values, now(), identifier))
                if not changed.rowcount:
                    return None
            else:
                identifier = uuid4().hex
                db.execute("INSERT INTO saved_inputs VALUES (?, ?, ?, ?, ?, ?, ?)", (identifier, *values, now(), now()))
        return self.get_input(identifier)

    def remove_input(self, identifier: str, *, schedules: bool = False) -> bool:
        table = "schedules" if schedules else "saved_inputs"
        with self.store.write() as db:
            return bool(db.execute(f"DELETE FROM {table} WHERE id=?", (identifier,)).rowcount)

    def create_schedule(self, body: ScheduleInput, config: dict) -> dict:
        identifier = uuid4().hex
        due = int(body.first_run_at.timestamp()) if body.first_run_at else int(time.time()) + body.interval_seconds
        with self.store.write() as db:
            db.execute("INSERT INTO schedules VALUES (?, ?, ?, ?, ?, ?, ?, 1, NULL, ?)",
                       (identifier, body.name, body.actor_id, dump(config), body.dataset_name,
                        body.interval_seconds, due, now()))
        return self.get_input(identifier, schedules=True)

    def set_enabled(self, identifier: str, enabled: bool) -> dict | None:
        current = int(time.time())
        with self.store.write() as db:
            db.execute("UPDATE schedules SET enabled=?, next_run=CASE WHEN enabled=0 AND ?=1 AND next_run<? "
                       "THEN ?+interval_seconds ELSE next_run END WHERE id=?", (enabled, enabled, current, current, identifier))
        return self.get_input(identifier, schedules=True)

    def enqueue_due(self, timestamp: int, limit: int = 10) -> list[str]:
        with self.store.write() as db:
            due = db.execute("SELECT schedules.* FROM schedules LEFT JOIN jobs ON last_job_id=jobs.id "
                             "WHERE enabled=1 AND next_run<=? AND (jobs.id IS NULL OR jobs.status NOT IN ('QUEUED','RUNNING')) "
                             "ORDER BY next_run LIMIT ?",
                             (timestamp, limit)).fetchall()
            jobs = []
            for schedule in due:
                interval = schedule["interval_seconds"]
                skipped_intervals = (timestamp - schedule["next_run"]) // interval
                next_run = schedule["next_run"] + (1 + skipped_intervals) * interval
                job = self.store.insert_job(db, schedule["actor_id"], schedule["input"],
                                            schedule["dataset_name"] or schedule["name"], "Scheduled job queued")
                db.execute("UPDATE schedules SET next_run=?, last_job_id=? WHERE id=?", (next_run, job, schedule["id"]))
                jobs.append(job)
            return jobs

    async def run(self, worker_wake: asyncio.Event):
        while True:
            if self.enqueue_due(int(time.time())):
                worker_wake.set()
            await asyncio.sleep(1)

    def settings(self) -> RuntimeSettings:
        rows = self.store.query("SELECT data FROM settings WHERE id=1")
        return RuntimeSettings.model_validate_json(rows[0]["data"]) if rows else RuntimeSettings()

    def update_settings(self, changes: dict) -> RuntimeSettings:
        with self.store.write() as db:
            row = db.execute("SELECT data FROM settings WHERE id=1").fetchone()
            original = json.loads(row["data"]) if row else RuntimeSettings().model_dump()
            value = RuntimeSettings.model_validate(original | changes)
            db.execute("INSERT INTO settings VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                       (value.model_dump_json(),))
            return value
