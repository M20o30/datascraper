"""SQLite jobs, checkpoints and incremental datasets."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .actor_core import CrawlTarget, redact_contacts
from .actors import Extraction
from .products import ProductInput, combine_product, product_identity

SCHEMA = """
CREATE TABLE jobs (
    id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, input TEXT NOT NULL, status TEXT NOT NULL,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, message TEXT
);
CREATE INDEX jobs_status_created ON jobs(status, created_at);
CREATE TABLE datasets (
    id TEXT PRIMARY KEY, job_id TEXT UNIQUE REFERENCES jobs(id), name TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE records (
    row_id INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL REFERENCES datasets(id),
    identity TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(dataset_id, identity)
);
CREATE INDEX records_dataset_row ON records(dataset_id, row_id);
CREATE TABLE checkpoints (
    job_id TEXT NOT NULL REFERENCES jobs(id), url TEXT NOT NULL, outcome TEXT NOT NULL,
    discovered INTEGER NOT NULL, duplicates INTEGER NOT NULL, retries INTEGER NOT NULL,
    PRIMARY KEY(job_id, url)
);
CREATE TABLE logs (
    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), created_at TEXT NOT NULL,
    level TEXT NOT NULL, message TEXT NOT NULL
);
CREATE INDEX logs_job_id ON logs(job_id, id);
"""

FRONTIER = """
CREATE TABLE frontier (
    job_id TEXT NOT NULL REFERENCES jobs(id), url TEXT NOT NULL, depth INTEGER NOT NULL,
    PRIMARY KEY(job_id, url)
);
"""

MIGRATIONS = (
    SCHEMA,
    FRONTIER,
    (
        "ALTER TABLE checkpoints ADD COLUMN diagnostics TEXT NOT NULL DEFAULT '{}';\n"
        "ALTER TABLE jobs ADD COLUMN end_reason TEXT;\n"
    ),
    """
    CREATE TABLE saved_inputs (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, actor_id TEXT NOT NULL, input TEXT NOT NULL,
        dataset_name TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE schedules (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, actor_id TEXT NOT NULL, input TEXT NOT NULL, dataset_name TEXT,
        interval_seconds INTEGER NOT NULL, next_run INTEGER NOT NULL, enabled INTEGER NOT NULL,
        last_job_id TEXT REFERENCES jobs(id), created_at TEXT NOT NULL
    );
    CREATE INDEX schedules_due ON schedules(enabled, next_run);
    CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id=1), data TEXT NOT NULL);
    CREATE TABLE exports (
        id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, format TEXT NOT NULL,
        filename TEXT NOT NULL, created_at TEXT NOT NULL, size_bytes INTEGER NOT NULL
    );
    CREATE INDEX exports_dataset ON exports(dataset_id, created_at);
    """,
    """
    ALTER TABLE frontier ADD COLUMN stage TEXT NOT NULL DEFAULT 'page';
    ALTER TABLE frontier ADD COLUMN candidate TEXT;
    CREATE TABLE product_aliases (
        dataset_id TEXT NOT NULL REFERENCES datasets(id), alias TEXT NOT NULL,
        row_id INTEGER NOT NULL REFERENCES records(row_id) ON DELETE CASCADE,
        PRIMARY KEY(dataset_id, alias)
    );
    CREATE INDEX product_aliases_row ON product_aliases(row_id);
    """,
    """
    ALTER TABLE datasets ADD COLUMN record_count INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE datasets ADD COLUMN visible INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE datasets ADD COLUMN source_datasets TEXT;
    UPDATE datasets SET record_count=(SELECT count(*) FROM records WHERE dataset_id=datasets.id);
    CREATE INDEX datasets_created ON datasets(created_at);
    CREATE INDEX jobs_created ON jobs(created_at);
    CREATE TRIGGER count_inserted_record AFTER INSERT ON records BEGIN
        UPDATE datasets SET record_count=record_count+1 WHERE id=NEW.dataset_id;
    END;
    CREATE TRIGGER count_deleted_record AFTER DELETE ON records BEGIN
        UPDATE datasets SET record_count=record_count-1 WHERE id=OLD.dataset_id;
    END;

    ALTER TABLE frontier ADD COLUMN finished INTEGER NOT NULL DEFAULT 0;
    UPDATE frontier SET finished=1 WHERE stage='fallback' OR EXISTS
        (SELECT 1 FROM checkpoints c WHERE c.job_id=frontier.job_id AND c.url=frontier.url);
    CREATE INDEX frontier_pending ON frontier(job_id,depth) WHERE finished=0;
    CREATE INDEX frontier_stages ON frontier(job_id,stage);

    ALTER TABLE jobs ADD COLUMN active_seconds REAL NOT NULL DEFAULT 0;
    UPDATE jobs SET active_seconds=max(0, (julianday(finished_at)-julianday(started_at))*86400)
        WHERE started_at IS NOT NULL AND finished_at IS NOT NULL;
    CREATE TABLE job_counters (
        job_id TEXT PRIMARY KEY REFERENCES jobs(id), requests_completed INTEGER NOT NULL, pages_visited INTEGER NOT NULL,
        failed_requests INTEGER NOT NULL, blocked_requests INTEGER NOT NULL, records_discovered INTEGER NOT NULL,
        duplicate_records INTEGER NOT NULL, retries INTEGER NOT NULL, last_checkpoint TEXT
    );
    INSERT INTO job_counters SELECT job_id, sum(outcome!='fallback'), sum(outcome='saved'), sum(outcome='failed'),
        sum(outcome='blocked'), sum(discovered), sum(duplicates), sum(retries), NULL FROM checkpoints GROUP BY job_id;
    CREATE TABLE job_diagnostics (
        job_id TEXT NOT NULL REFERENCES jobs(id), key TEXT NOT NULL, total INTEGER NOT NULL, PRIMARY KEY(job_id,key)
    );
    INSERT INTO job_diagnostics SELECT c.job_id, j.key, sum(j.value)
        FROM checkpoints c JOIN json_each(c.diagnostics) j WHERE j.type='integer' AND j.value != 0
        GROUP BY c.job_id,j.key;
    CREATE TRIGGER count_checkpoint AFTER INSERT ON checkpoints BEGIN
        INSERT INTO job_counters VALUES (NEW.job_id, NEW.outcome!='fallback', NEW.outcome='saved',
            NEW.outcome='failed', NEW.outcome='blocked', NEW.discovered, NEW.duplicates, NEW.retries,
            strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
        ON CONFLICT(job_id) DO UPDATE SET
            requests_completed=requests_completed+excluded.requests_completed,
            pages_visited=pages_visited+excluded.pages_visited, failed_requests=failed_requests+excluded.failed_requests,
            blocked_requests=blocked_requests+excluded.blocked_requests, records_discovered=records_discovered+excluded.records_discovered,
            duplicate_records=duplicate_records+excluded.duplicate_records, retries=retries+excluded.retries,
            last_checkpoint=excluded.last_checkpoint;
        INSERT INTO job_diagnostics SELECT NEW.job_id, j.key, j.value FROM json_each(NEW.diagnostics) j
            WHERE j.type='integer' AND j.value != 0 ON CONFLICT(job_id,key) DO UPDATE SET total=total+excluded.total;
        UPDATE frontier SET finished=1 WHERE job_id=NEW.job_id AND url=NEW.url;
    END;

    CREATE TABLE job_image_receipts (
        job_id TEXT NOT NULL REFERENCES jobs(id), scoped INTEGER NOT NULL, url TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY(job_id,scoped,url)
    );
    CREATE TABLE job_image_hashes (
        job_id TEXT NOT NULL REFERENCES jobs(id), hash TEXT NOT NULL, bytes INTEGER NOT NULL, PRIMARY KEY(job_id,hash)
    );
    """,
)

COUNTERS = (
    "requests_completed", "pages_visited", "failed_requests", "blocked_requests",
    "records_discovered", "duplicate_records", "retries",
)
DIAGNOSTICS = (
    "invalid_records", "filtered_records", "pages_without_products", "listing_pages", "listing_pages_with_next",
    "listing_pagination_mismatch", "detail_pages", "details_extracted", "details_complete", "details_partial",
    "detail_field_description", "detail_field_location", "detail_field_category", "detail_field_subcategory",
    "detail_field_published_at", "detail_field_brand", "detail_field_model", "detail_field_image",
    "detail_unparsed_publication_date", "detail_extraction_failures", "detail_request_failures", "listing_request_failures",
    "listing_limit_skips", "detail_limit_skips", "request_budget_skips", "image_downloads", "image_download_attempts",
    "image_storage_limits", "fallback_records", "malformed_metadata", "image_download_failures", "not_modified_pages",
    "image_transfers", "image_reuses",
)
EXPORT_ROWS = """SELECT data FROM records WHERE dataset_id=? AND (?='' OR instr(lower(data),lower(?))>0)
    ORDER BY row_id LIMIT ? OFFSET ?"""

def now() -> str:
    return datetime.now(UTC).isoformat()


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "datascraper.sqlite3"
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError(f"Unsupported storage schema version {version}")
            if version < len(MIGRATIONS):
                changes = "\n".join(MIGRATIONS[version:])
                db.executescript(f"BEGIN IMMEDIATE;\n{changes}\nPRAGMA user_version={len(MIGRATIONS)}; COMMIT;")

    def connect(self, *, check_same_thread: bool = True):
        db = sqlite3.connect(self.database, timeout=5, check_same_thread=check_same_thread)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def write(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def query(self, sql: str, params=()) -> list[dict]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(sql, params)]

    def create_job(self, actor_id: str, config: dict, name: str) -> str:
        with self.write() as db:
            return self.insert_job(db, actor_id, dump(config), name)

    def insert_job(self, db, actor_id: str, config: str, name: str, message: str = "Job queued") -> str:
        job, dataset = uuid4().hex, uuid4().hex
        created = now()
        db.execute("INSERT INTO jobs(id, actor_id, input, status, created_at) VALUES (?, ?, ?, 'QUEUED', ?)",
                   (job, actor_id, config, created))
        db.execute("INSERT INTO datasets(id,job_id,name,created_at) VALUES (?, ?, ?, ?)", (dataset, job, name, created))
        self.log(db, job, "INFO", message)
        return job

    def job(self, job_id: str) -> dict | None:
        rows = self.query("SELECT jobs.*, datasets.id AS dataset_id FROM jobs LEFT JOIN datasets ON job_id=jobs.id "
                          "WHERE jobs.id=?", (job_id,))
        if not rows:
            return None
        job = rows[0]
        job["input"] = json.loads(job["input"])
        job["metrics"] = self.metrics(job_id)
        elapsed = job["active_seconds"]
        running = job["status"] == "RUNNING" and job["started_at"]
        if running:
            elapsed += max(0, (datetime.now(UTC) - datetime.fromisoformat(job["started_at"])).total_seconds())
        records = job["metrics"]["unique_records"]
        rate = records / elapsed if elapsed > 0 else 0
        target = job["input"].get("max_records", 100)
        job["elapsed_seconds"] = elapsed
        job["records_per_second"] = rate
        job["eta_seconds"] = (target - records) / rate if running and records >= 5 and target > records and rate else None
        return job

    def jobs(self, limit: int, offset: int) -> list[dict]:
        rows = self.query("SELECT id FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))
        return [self.job(row["id"]) for row in rows]

    def dataset(self, dataset_id: str) -> dict | None:
        rows = self.query("SELECT * FROM datasets WHERE id=? AND visible=1", (dataset_id,))
        return rows[0] if rows else None

    def datasets(self, limit: int, offset: int) -> list[dict]:
        return self.query("SELECT * FROM datasets WHERE visible=1 ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))

    def records(self, dataset_id: str, limit: int, offset: int, search: str = "") -> list[dict]:
        rows = self.query("SELECT data FROM records WHERE dataset_id=? AND instr(lower(data), lower(?)) > 0 "
                          "ORDER BY row_id LIMIT ? OFFSET ?", (dataset_id, search, limit, offset))
        return [json.loads(row["data"]) for row in rows]

    def record_stream(self, dataset_id: str, search: str = "", offset: int = 0, limit: int = -1):
        with closing(self.connect(check_same_thread=False)) as db:
            cursor = db.execute(EXPORT_ROWS, (dataset_id, search, search, limit, offset))
            for row in cursor:
                yield row[0]

    def discovered_urls(self, dataset_id: str, limit: int, offset: int, search: str) -> list[str]:
        rows = self.query("""SELECT json_extract(data, '$.url') AS url FROM records
            WHERE dataset_id=? AND json_type(data, '$.url')='text' AND json_type(data, '$.provider')='text'
                AND instr(lower(data), lower(?)) > 0
                AND (url LIKE 'https://%' OR url LIKE 'http://%')
            GROUP BY url ORDER BY min(row_id) LIMIT ? OFFSET ?""", (dataset_id, search, limit, offset))
        return [row["url"] for row in rows]

    def metrics(self, job: str) -> dict:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            metrics = dict.fromkeys(COUNTERS + DIAGNOSTICS, 0)
            counters = db.execute("SELECT * FROM job_counters WHERE job_id=?", (job,)).fetchone()
            if counters:
                metrics.update((key, counters[key]) for key in COUNTERS)
            metrics.update(db.execute("SELECT key,total FROM job_diagnostics WHERE job_id=?", (job,)))
            metrics["details_queued"] = db.execute(
                "SELECT count(*) FROM frontier WHERE job_id=? AND stage='detail'", (job,),
            ).fetchone()[0]
            count = db.execute("SELECT record_count FROM datasets WHERE job_id=?", (job,)).fetchone()
            metrics["unique_records"] = count[0] if count else 0
            return metrics

    @staticmethod
    def log(db, job: str, level: str, message: str) -> None:
        db.execute("INSERT INTO logs(job_id, created_at, level, message) VALUES (?, ?, ?, ?)",
                   (job, now(), level, message))
        row = db.execute("SELECT json_extract(data, '$.log_entries_per_job') FROM settings WHERE id=1").fetchone()
        retain = row[0] if row and row[0] is not None else 500
        db.execute("DELETE FROM logs WHERE job_id=? AND id < coalesce((SELECT id FROM logs WHERE job_id=? "
                   "ORDER BY id DESC LIMIT 1 OFFSET ?), 0)", (job, job, retain - 1))

    def logs(self, job: str, after: int, limit: int) -> list[dict]:
        return self.query("SELECT id, created_at, level, message FROM logs WHERE job_id=? AND id>? "
                          "ORDER BY id LIMIT ?", (job, after, limit))

    def pending_frontier(self, job: str, limit: int) -> list[dict]:
        return self._frontier_rows(
            "SELECT url,depth,stage,candidate,finished FROM frontier WHERE job_id=? AND finished=0 "
            "ORDER BY depth,rowid LIMIT ?", (job, limit),
        )

    def frontier_matches(self, job: str, urls) -> list[dict]:
        return self._frontier_rows(
            "SELECT f.url,depth,stage,candidate,finished,c.outcome FROM frontier f "
            "LEFT JOIN checkpoints c ON c.job_id=f.job_id AND c.url=f.url WHERE f.job_id=? "
            "AND f.url IN (SELECT value FROM json_each(?))", (job, dump(list(urls))),
        )

    def frontier_counts(self, job: str) -> dict[str, int]:
        return {row["stage"]: row["total"] for row in self.query(
            "SELECT stage,count(*) AS total FROM frontier WHERE job_id=? GROUP BY stage", (job,),
        )}

    def _frontier_rows(self, sql: str, params) -> list[dict]:
        rows = self.query(sql, params)
        for row in rows:
            row["candidate"] = json.loads(row["candidate"]) if row["candidate"] else None
        return rows

    def listing_fallbacks(self, job: str):
        position = 0
        while rows := self.query("""SELECT f.rowid AS position, f.url, f.candidate, c.outcome FROM frontier f
            LEFT JOIN checkpoints c ON c.job_id=f.job_id AND c.url=f.url
            WHERE f.job_id=? AND f.rowid>? AND json_type(f.candidate,'$.name')='text'
              AND (c.outcome IS NULL OR c.outcome!='saved') ORDER BY f.rowid LIMIT 100""", (job, position)):
            for row in rows:
                yield row["url"], json.loads(row["candidate"]), row["outcome"]
            position = rows[-1]["position"]

    def save_frontier(self, job: str, requests: list[CrawlTarget]) -> None:
        with self.write() as db:
            self._save_frontier(db, job, requests)

    @staticmethod
    def _save_frontier(db, job: str, requests: list[CrawlTarget]) -> None:
        db.executemany(
            """INSERT INTO frontier(job_id,url,depth,stage,candidate,finished) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id,url) DO UPDATE SET candidate=coalesce(excluded.candidate, frontier.candidate)""",
            ((job, item.url, item.depth, item.stage, dump(item.candidate) if item.candidate else None, item.stage == "fallback")
             for item in requests),
        )

    @staticmethod
    def _insert_record(db, dataset, identity, item, limits, capacity, *, latest=False) -> int:
        key = hashlib.sha256(identity.encode()).hexdigest()
        if not latest and not isinstance(limits, ProductInput):
            if not capacity:
                return 0
            return db.execute("INSERT INTO records(dataset_id, identity, data) VALUES (?, ?, ?) "
                              "ON CONFLICT(dataset_id, identity) DO NOTHING", (dataset, key, dump(item))).rowcount
        urls = {item[name] for name in ("canonical_url", "detail_source_url") if item.get(name)}
        aliases = {key, *(hashlib.sha256(url.encode()).hexdigest() for url in urls)}
        marks = ",".join("?" for _ in aliases)
        matches = db.execute(f"""SELECT row_id, data FROM records WHERE row_id IN (
            SELECT row_id FROM records WHERE dataset_id=? AND identity=?
            UNION SELECT row_id FROM product_aliases WHERE dataset_id=? AND alias IN ({marks})
        ) ORDER BY row_id""", (dataset, key, dataset, *sorted(aliases))).fetchall()
        if latest and item.get("source_id"):
            matches = [match for match in matches if json.loads(match["data"]).get("source_id") in (None, "", item["source_id"])]
        if not matches:
            if not capacity:
                return 0
            row_id = db.execute("INSERT INTO records(dataset_id, identity, data) VALUES (?, ?, ?)",
                                (dataset, key, dump(item))).lastrowid
        else:
            row_id = matches[0]["row_id"]
            for match in matches:
                previous = json.loads(match["data"])
                if latest:
                    if datetime.fromisoformat(previous["collected_at"]) > datetime.fromisoformat(item["collected_at"]):
                        item = previous
                else:
                    rank = {"enriched": 2, "partial": 1}
                    previous_score = (rank.get(previous.get("detail_status"), 0),
                                      -len(previous.get("detail_missing_fields", [])), len(previous.get("detail_fields", [])))
                    item_score = (rank.get(item.get("detail_status"), 0),
                                  -len(item.get("detail_missing_fields", [])), len(item.get("detail_fields", [])))
                    prefer_previous = previous_score[0] > 0 and previous_score >= item_score
                    primary, fallback = (previous, item) if prefer_previous else (item, previous)
                    item = combine_product(primary, fallback, limits.max_images_per_product)
                    if assets := primary.get("images", []) + fallback.get("images", []):
                        by_url = {asset["image_url"]: asset for asset in reversed(assets)}
                        item["images"] = [by_url[url] for url in item["image_urls"] if url in by_url]
                if match["row_id"] != row_id:
                    db.execute("UPDATE product_aliases SET row_id=? WHERE row_id=?", (row_id, match["row_id"]))
                    db.execute("DELETE FROM records WHERE row_id=?", (match["row_id"],))
            db.execute("UPDATE records SET data=? WHERE row_id=?", (dump(item), row_id))
        db.executemany("INSERT OR IGNORE INTO product_aliases VALUES (?, ?, ?)",
                       ((dataset, alias, row_id) for alias in sorted(aliases)))
        return 1 - len(matches)

    def save_page(self, job: str, dataset: str, url: str, extraction: Extraction, retries: int, limits,
                  requests: list[CrawlTarget] | None = None) -> bool:
        with self.write() as db:
            if db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] != "RUNNING":
                return True
            counts = db.execute("SELECT pages_visited,requests_completed FROM job_counters WHERE job_id=?", (job,)).fetchone()
            pages, requests_completed = counts or (0, 0)
            count = db.execute("SELECT record_count FROM datasets WHERE id=?", (dataset,)).fetchone()[0]
            if pages >= limits.max_pages or count >= limits.max_records or requests_completed >= limits.request_budget:
                return True
            exists = db.execute("SELECT 1 FROM checkpoints WHERE job_id=? AND url=?", (job, url)).fetchone()
            if not exists:
                duplicates = 0
                for identity, item in extraction.records:
                    added = self._insert_record(db, dataset, identity, item, limits, count < limits.max_records)
                    duplicates += int(added <= 0)
                    count += added
                    if count >= limits.max_records:
                        break
                discovered = len(extraction.records) + sum(extraction.diagnostics.get(key, 0)
                                                           for key in ("invalid_records", "filtered_records"))
                db.execute("INSERT INTO checkpoints VALUES (?, ?, 'saved', ?, ?, ?, ?)",
                           (job, url, discovered, duplicates, retries, dump(extraction.diagnostics)))
                if requests:
                    self._save_frontier(db, job, requests)
                stage = next((stage for stage in ("listing", "detail") if extraction.diagnostics.get(f"{stage}_pages")), "page")
                db.execute("UPDATE frontier SET candidate=NULL, stage=CASE WHEN stage='page' THEN ? ELSE stage END "
                           "WHERE job_id=? AND url=?", (stage, job, url))
                pages += 1
                requests_completed += 1
        return pages >= limits.max_pages or count >= limits.max_records or requests_completed >= limits.request_budget

    def record_failure(self, job: str, url: str, category: str, message: str, retries: int, stage: str = "page") -> None:
        with self.write() as db:
            if db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] != "RUNNING":
                return
            diagnostics = {f"{stage}_request_failures": 1} if stage in {"listing", "detail"} else {}
            inserted = db.execute("INSERT INTO checkpoints VALUES (?, ?, ?, 0, 0, ?, ?) "
                                  "ON CONFLICT(job_id, url) DO NOTHING", (job, url, category, retries, dump(diagnostics)))
            if inserted.rowcount:
                self.log(db, job, "WARNING", f"{stage.capitalize()} request: {message}" if diagnostics else message)

    def save_fallback(self, job: str, dataset: str, url: str, extraction: Extraction, limits: ProductInput) -> bool:
        with self.write() as db:
            if db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] != "RUNNING":
                return True
            count = db.execute("SELECT record_count FROM datasets WHERE id=?", (dataset,)).fetchone()[0]
            if count >= limits.max_records:
                return True
            duplicates = added_count = 0
            for identity, item in extraction.records:
                added = self._insert_record(db, dataset, identity, item, limits, count < limits.max_records)
                count += added
                duplicates += int(added <= 0)
                added_count += int(added > 0)
            diagnostics = extraction.diagnostics | {"fallback_records": added_count}
            db.execute("INSERT INTO checkpoints VALUES (?, ?, 'fallback', ?, ?, 0, ?)",
                       (job, f"fallback:{url}", len(extraction.records), duplicates, dump(diagnostics)))
            db.execute("UPDATE frontier SET candidate=NULL WHERE job_id=? AND url=?", (job, url))
            return count >= limits.max_records

    def claim(self) -> str | None:
        with self.write() as db:
            row = db.execute("SELECT id FROM jobs WHERE status='QUEUED' ORDER BY created_at LIMIT 1").fetchone()
            if row is None:
                return None
            job = row[0]
            db.execute("UPDATE jobs SET status='RUNNING', started_at=?, finished_at=NULL WHERE id=?", (now(), job))
            self.log(db, job, "INFO", "Collection started")
            return job

    def transition(self, job: str, old: tuple[str, ...], new: str, message: str,
                   end_reason: str | None = None, *, reconciled: bool = False) -> bool:
        with self.write() as db:
            placeholders = ", ".join("?" for _ in old)
            timestamp = None if new == "QUEUED" else now()
            updated = db.execute(f"""UPDATE jobs SET status=?, message=?, finished_at=?, end_reason=?,
                active_seconds=active_seconds+CASE WHEN status='RUNNING' THEN max(0, 86400*(
                    julianday(CASE WHEN ? THEN coalesce(
                        (SELECT last_checkpoint FROM job_counters WHERE job_id=jobs.id), started_at)
                        ELSE coalesce(?,started_at) END) - julianday(started_at)
                )) ELSE 0 END WHERE id=? """
                                 f"AND status IN ({placeholders})",
                                 (new, message, timestamp, end_reason, reconciled, timestamp, job, *old))
            if updated.rowcount:
                self.log(db, job, "INFO", message)
            return bool(updated.rowcount)

    def reconcile(self) -> None:
        with self.write() as db:
            db.execute("DELETE FROM records WHERE dataset_id IN (SELECT id FROM datasets WHERE visible=0)")
            db.execute("DELETE FROM datasets WHERE visible=0")
        for job in self.query("SELECT id FROM jobs WHERE status='RUNNING'"):
            self.transition(job["id"], ("RUNNING",), "INTERRUPTED", "Previous worker stopped during collection",
                            reconciled=True)

    def consolidate(self, datasets: list[str], name: str, check_space) -> str:
        """Publish a bounded-memory snapshot, keeping the latest observation of each product."""
        identifier = uuid4().hex
        selection = dump(datasets)
        condition = "id IN (SELECT value FROM json_each(?)) AND visible=1"
        try:
            with closing(self.connect()) as source:
                source.execute("BEGIN")
                batches = source.execute(f"SELECT id FROM datasets WHERE {condition} ORDER BY created_at,id",
                                         (selection,)).fetchall()
                if len(batches) != len(datasets):
                    raise ValueError("One or more selected datasets are unavailable")
                check_space()
                with self.write() as db:
                    db.execute("""INSERT INTO datasets(id,name,created_at,visible,source_datasets) VALUES (?,?,?,0,?)""",
                               (identifier, name, now(), selection))
                inspected = 0
                for (batch,) in batches:
                    cursor = source.execute("SELECT data FROM records WHERE dataset_id=? ORDER BY row_id", (batch,))
                    while rows := cursor.fetchmany(256):
                        inspected += len(rows)
                        if inspected > 1_000_000:
                            raise ValueError("Select batches totaling at most 1,000,000 records per consolidation")
                        check_space()
                        with self.write() as db:
                            for (data,) in rows:
                                item = json.loads(data)
                                if not all(isinstance(item.get(key), str) for key in ("source_website", "name", "source_url")):
                                    raise TypeError("Select datasets containing normalized product records")
                                try:
                                    stamp = datetime.fromisoformat(item.get("collected_at", ""))
                                    if stamp.tzinfo is None:
                                        raise ValueError
                                except (ValueError, TypeError):
                                    raise ValueError("Product records need a timestamp with a time zone") from None
                                identity = product_identity(item)
                                redact_contacts(item)
                                self._insert_record(db, identifier, identity, item, None, True, latest=True)
            with self.write() as db:
                db.execute("UPDATE datasets SET visible=1 WHERE id=?", (identifier,))
        except BaseException:
            with suppress(sqlite3.Error), self.write() as db:
                db.execute("DELETE FROM records WHERE dataset_id=? AND EXISTS "
                           "(SELECT 1 FROM datasets WHERE id=? AND visible=0)", (identifier, identifier))
                db.execute("DELETE FROM datasets WHERE id=? AND visible=0", (identifier,))
            raise
        return identifier

    def asset_receipt(self, job: str, scoped: bool, url: str) -> dict | None:
        rows = self.query("SELECT data FROM job_image_receipts WHERE job_id=? AND scoped=? AND url=?", (job, scoped, url))
        return json.loads(rows[0]["data"]) if rows else None

    def save_asset_receipt(self, job: str, scoped: bool, url: str, asset: dict) -> None:
        with self.write() as db:
            db.execute("INSERT OR IGNORE INTO job_image_hashes VALUES (?, ?, ?)",
                       (job, asset["sha256"], asset["size_bytes"]))
            db.execute("INSERT INTO job_image_receipts VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET data=excluded.data",
                       (job, scoped, url, dump(asset)))

    def has_asset_hash(self, job: str, digest: str) -> bool:
        return bool(self.query("SELECT 1 FROM job_image_hashes WHERE job_id=? AND hash=?", (job, digest)))

    def job_image_bytes(self, job: str) -> int:
        return self.query("SELECT coalesce(sum(bytes),0) AS bytes FROM job_image_hashes WHERE job_id=?", (job,))[0]["bytes"]

    def seed_job_image_hashes(self, job: str, dataset: str) -> None:
        with self.write() as db:
            if db.execute("SELECT 1 FROM job_image_hashes WHERE job_id=? LIMIT 1", (job,)).fetchone():
                return
            db.execute("""INSERT INTO job_image_hashes SELECT ?, j.value ->> '$.sha256',
                max(j.value ->> '$.size_bytes')
                FROM records r JOIN json_each(r.data,'$.images') j
                WHERE r.dataset_id=? AND CASE WHEN j.type='object' THEN
                    j.value ->> '$.download_status'='downloaded' AND json_type(j.value, '$.sha256')='text'
                    AND json_type(j.value, '$.size_bytes')='integer' END
                GROUP BY j.value ->> '$.sha256'""", (job, dataset))

    def dataset_quality(self, dataset: str) -> dict:
        counts = self.query("""SELECT count(*) AS total,
            coalesce(sum((json_extract(data, '$.download_status') IS 'downloaded') +
            (SELECT count(*) FROM json_each(data, '$.images') WHERE type='object'
             AND CASE WHEN type='object' THEN json_extract(value, '$.download_status')='downloaded' END)), 0) AS downloaded_images,
            count(*) FILTER (WHERE json_type(data, '$.condition_group')='text') AS product_records,
            count(*) FILTER (WHERE json_type(data, '$.provider')='text' AND json_type(data, '$.url')='text') AS discovery_records
            FROM records WHERE dataset_id=?""", (dataset,))[0]
        fields = self.query("SELECT j.key AS field, count(*) FILTER (WHERE j.type!='null' AND j.value NOT IN ('','[]','{}')) AS present "
                            "FROM records r JOIN json_each(r.data) j WHERE r.dataset_id=? GROUP BY j.key ORDER BY j.key", (dataset,))
        fields = [field | {"missing": counts["total"] - field["present"]} for field in fields]
        sizes = self.query("""SELECT count(*) AS unique_product_images, coalesce(sum(bytes),0) AS product_image_bytes
            FROM (SELECT j.value ->> '$.sha256' AS hash, max(j.value ->> '$.size_bytes') AS bytes
                FROM records r JOIN json_each(r.data, '$.images') j
                WHERE r.dataset_id=? AND CASE WHEN j.type='object' THEN
                    j.value ->> '$.download_status'='downloaded' AND j.value ->> '$.sha256' IS NOT NULL
                    AND json_type(j.value, '$.size_bytes')='integer' END GROUP BY hash)""", (dataset,))[0]
        return counts | {"fields": fields} | sizes

    def delete_dataset(self, dataset: str) -> str:
        with self.write() as db:
            row = db.execute("SELECT jobs.status FROM datasets LEFT JOIN jobs ON datasets.job_id=jobs.id "
                             "WHERE datasets.id=? AND datasets.visible=1", (dataset,)).fetchone()
            if row is None:
                return "missing"
            if row[0] in {"QUEUED", "RUNNING", "INTERRUPTED"}:
                return "active"
            db.execute("DELETE FROM records WHERE dataset_id=?", (dataset,))
            db.execute("DELETE FROM datasets WHERE id=?", (dataset,))
            return "deleted"

    def record_export(self, dataset: str, fmt: str, path: Path) -> None:
        with self.write() as db:
            db.execute("INSERT INTO exports VALUES (?, ?, ?, ?, ?, ?)",
                       (uuid4().hex, dataset, fmt, path.name, now(), path.stat().st_size))

    def exports(self, dataset: str, limit: int, offset: int) -> list[dict]:
        return self.query("SELECT * FROM exports WHERE dataset_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                          (dataset, limit, offset))
