"""Incremental, checksummed dataset backups and read-only imports."""

import csv
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .images import ASSET_PATH, FORMATS, image_signature, save_image
from .storage import EXPORT_ROWS, Store, dump, now

MAX_UPLOAD = 128 * 1024 * 1024
MAX_CONTENT = 512 * 1024 * 1024
MAX_ROW = 6 * 1024 * 1024
MAX_JSON_IMPORT = 8 * 1024 * 1024
MAX_ROWS = 1_000_000
IDENTITY = re.compile(r"[a-f0-9]{64}")
MAX_IMAGES = 5000
MAX_IMAGE = 5 * 1024 * 1024
MAX_EXPORT_IMAGES = 50_000
MAX_ZIP_EXPORT_BYTES = 16 * 1024**3


class InvalidArchive(ValueError):
    pass


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(ge=1, le=1)
    dataset_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1, max_length=100)
    created_at: str = Field(min_length=1, max_length=50)
    backed_up_at: str = Field(min_length=1, max_length=50)
    record_count: int = Field(ge=0, le=MAX_ROWS)
    records_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_checksums: dict[str, str] = Field(default_factory=dict, max_length=MAX_IMAGES)


def image_paths(record: dict):
    images = record.get("images")
    assets = [record]
    if isinstance(images, list):
        assets.extend(item for item in images if isinstance(item, dict))
    for asset in assets:
        if isinstance(name := asset.get("local_image_path"), str) and ASSET_PATH.fullmatch(name):
            yield asset, name


def add_images(archive: ZipFile, root: Path, names: set[str], remaining: int,
               *, max_images: int = MAX_IMAGES, check_space=None) -> dict[str, str]:
    checksums = {}
    if len(names) > max_images:
        raise InvalidArchive("Dataset has too many associated images for one archive")
    for name in sorted(names):
        matches = ASSET_PATH.fullmatch(name)
        if not matches:
            raise InvalidArchive("Invalid image path")
        source = root / name
        if not source.is_file() or source.is_symlink() or source.resolve().parent != (root / "images").resolve():
            raise InvalidArchive("An associated image is missing")
        with source.open("rb") as file:
            data = file.read(MAX_IMAGE + 1)
        remaining -= len(data)
        checksum = hashlib.sha256(data).hexdigest()
        if remaining < 0 or len(data) > MAX_IMAGE or checksum != matches[1]:
            raise InvalidArchive("An associated image exceeded limits or failed its checksum")
        if check_space:
            check_space(len(data))
        archive.writestr(name, data)
        checksums[name] = checksum
    return checksums


def create_backup(store: Store, dataset_id: str, include_images: bool = False) -> tuple[Path, Manifest]:
    destination = store.root / "backups"
    destination.mkdir(exist_ok=True)
    timestamp = now().replace(":", "").replace("+", "-")
    path = destination / f"{dataset_id}-{timestamp}-{uuid4().hex[:8]}.zip"
    with NamedTemporaryFile(dir=destination, suffix=".tmp", delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        with closing(store.connect()) as db, ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as archive:
            db.execute("BEGIN")
            dataset = db.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
            if dataset is None:
                raise InvalidArchive("Dataset no longer exists")
            digest = hashlib.sha256()
            size = count = 0
            image_names = set()
            with archive.open("records.jsonl", "w") as writer:
                records = db.execute("SELECT identity, data FROM records WHERE dataset_id=? ORDER BY row_id", (dataset_id,))
                for row in records:
                    line = f'{{"identity":"{row["identity"]}","data":{row["data"]}}}\n'.encode()
                    size += len(line)
                    count += 1
                    if size > MAX_CONTENT or count > MAX_ROWS or len(line) > MAX_ROW:
                        raise InvalidArchive("Dataset exceeded backup limits")
                    digest.update(line)
                    writer.write(line)
                    if include_images:
                        image_names.update(name for _, name in image_paths(json.loads(row["data"])))
            checksums = add_images(archive, store.root, image_names, MAX_CONTENT - size)
            manifest = Manifest(schema_version=1, dataset_id=dataset_id, name=dataset["name"],
                                created_at=dataset["created_at"], backed_up_at=now(), record_count=count,
                                records_sha256=digest.hexdigest(), image_checksums=checksums)
            archive.writestr("manifest.json", manifest.model_dump_json())
        if temp_path.stat().st_size > MAX_UPLOAD:
            raise InvalidArchive("Compressed backup exceeded the restore upload limit")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path, manifest


def create_image_archive(store: Store, dataset_id: str, target: Path, *, search="", offset=0,
                         limit=-1, include_images=True, check_space=None) -> None:
    names = set()
    with closing(store.connect()) as db, ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        db.execute("BEGIN")
        params = (dataset_id, search, search, limit, offset)
        product = db.execute("""SELECT 1 FROM datasets d LEFT JOIN jobs j ON d.job_id=j.id WHERE d.id=? AND (
            d.source_datasets IS NOT NULL OR j.actor_id IN ('product','marketplace') OR EXISTS (
                SELECT 1 FROM records WHERE dataset_id=d.id AND json_type(data,'$.condition_group')='text'))""",
                             (dataset_id,)).fetchone()
        total = 0
        if product:
            next_space_check = 0
            with archive.open("records.jsonl", "w", force_zip64=True) as writer:
                for row in db.execute(EXPORT_ROWS, params):
                    data = row[0]
                    if include_images:
                        names.update(name for _, name in image_paths(json.loads(data)))
                    line = (data + "\n").encode()
                    total += len(line)
                    if total > MAX_ZIP_EXPORT_BYTES or len(names) > MAX_EXPORT_IMAGES:
                        raise InvalidArchive("ZIP export exceeded its limits. Select a smaller record range.")
                    if check_space and total >= next_space_check:
                        check_space(len(line))
                        next_space_check = total + 8 * 1024**2
                    writer.write(line)
        else:
            for row in db.execute(EXPORT_ROWS, params):
                names.update(name for _, name in image_paths(json.loads(row[0])))
                if len(names) > MAX_EXPORT_IMAGES:
                    raise InvalidArchive("ZIP export exceeded its image limit. Select a smaller record range.")
        if not names and not product:
            raise InvalidArchive("Dataset has no downloaded images")
        checksums = add_images(archive, store.root, names, MAX_ZIP_EXPORT_BYTES - total,
                              max_images=MAX_EXPORT_IMAGES, check_space=check_space)
        archive.writestr("manifest.json", dump({"schema_version": 1, "dataset_id": dataset_id, "sha256": checksums}))


def verify_images(archive: ZipFile, manifest: Manifest, root: Path | None = None,
                  references: set[str] | None = None) -> None:
    types = {extension: mime for mime, extension in FORMATS.items()}
    for name, digest in manifest.image_checksums.items():
        match = ASSET_PATH.fullmatch(name)
        if not match or digest != match[1] or (references is not None and name not in references):
            raise InvalidArchive("Invalid image entry in backup manifest")
        entry = archive.getinfo(name)
        if entry.file_size > MAX_IMAGE:
            raise InvalidArchive("Image in backup exceeded the file size limit")
        with archive.open(entry) as file:
            data = file.read(MAX_IMAGE + 1)
        mime = types[match[2]]
        if len(data) > MAX_IMAGE or not image_signature(data, mime) or hashlib.sha256(data).hexdigest() != digest:
            raise InvalidArchive("An image in the backup failed validation")
        if root is not None:
            save_image(root, data, mime, MAX_IMAGE)


def validate_record(data: object) -> dict:
    if not isinstance(data, dict) or len(data) > 200 or any(
        not isinstance(key, str) or not key or len(key) > 200 for key in data
    ):
        raise InvalidArchive("Each record must be a JSON object with up to 200 named fields")
    return data


def read_backup(file, store: Store | None = None, name: str | None = None) -> tuple[Manifest, str | None]:
    def process(db, archive, manifest, dataset_id):
        if db is not None:
            db.execute("INSERT INTO datasets(id,job_id,name,created_at) VALUES (?, NULL, ?, ?)", (dataset_id, name or manifest.name, now()))
        digest = hashlib.sha256()
        count = size = 0
        image_refs = set()
        with archive.open("records.jsonl") as reader:
            while line := reader.readline(MAX_ROW + 1):
                count += 1
                size += len(line)
                if len(line) > MAX_ROW or size > MAX_CONTENT or count > MAX_ROWS:
                    raise InvalidArchive("Backup exceeded archive limits")
                digest.update(line)
                record = json.loads(line)
                if not isinstance(record, dict) or set(record) != {"identity", "data"}:
                    raise InvalidArchive("Invalid backup record")
                identity = record["identity"]
                if not isinstance(identity, str) or not IDENTITY.fullmatch(identity):
                    raise InvalidArchive("Invalid backup record identity")
                validated = validate_record(record["data"])
                for asset, image_path in image_paths(validated):
                    if image_path in manifest.image_checksums:
                        image_refs.add(image_path)
                    elif db is not None and not (store.root / image_path).is_file():
                        asset.update(local_image_path=None, download_status="not_in_backup")
                if db is not None:
                    db.execute("INSERT INTO records(dataset_id, identity, data) VALUES (?, ?, ?)",
                               (dataset_id, identity, dump(validated)))
        if count != manifest.record_count or digest.hexdigest() != manifest.records_sha256:
            raise InvalidArchive("Backup record count or SHA-256 checksum did not match")
        verify_images(archive, manifest, store.root if db is not None else None, image_refs)

    try:
        with ZipFile(file) as archive:
            entries = archive.infolist()
            required = {"records.jsonl", "manifest.json"}
            names = set(archive.namelist())
            if not required <= names or len(names) != len(entries) or len(names) > MAX_IMAGES + 2:
                raise InvalidArchive("Archive contains unsafe or duplicate entries")
            if any(entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED} or entry.flag_bits & 1 for entry in entries):
                raise InvalidArchive("Backup entries must be stored or deflated, without encryption")
            manifest_info = archive.getinfo("manifest.json")
            if manifest_info.file_size > 1024 * 1024 or sum(entry.file_size for entry in entries) > MAX_CONTENT:
                raise InvalidArchive("Backup exceeded archive limits")
            manifest = Manifest.model_validate_json(archive.read(manifest_info))
            if names != required | set(manifest.image_checksums):
                raise InvalidArchive("Archive entries differ from the manifest")
            if store is None:
                process(None, archive, manifest, None)
                return manifest, None
            dataset_id = uuid4().hex
            with store.write() as db:
                process(db, archive, manifest, dataset_id)
            return manifest, dataset_id
    except InvalidArchive:
        raise
    except (BadZipFile, ValueError, ValidationError, RecursionError, RuntimeError, sqlite3.IntegrityError) as exc:
        raise InvalidArchive("Invalid or unsupported backup archive") from exc


def imported_records(file, fmt: str):
    if fmt == "json":
        data = file.read(MAX_JSON_IMPORT + 1)
        if len(data) > MAX_JSON_IMPORT:
            raise InvalidArchive("JSON import exceeds 8 MiB. Use JSONL for a larger import.")
        parsed = json.loads(data)
        if not isinstance(parsed, list):
            raise InvalidArchive("JSON imports require an array of objects")
        yield from parsed
    elif fmt == "jsonl":
        while line := file.readline(MAX_ROW + 1):
            if len(line) > MAX_ROW:
                raise InvalidArchive("Import record exceeded the line limit")
            if line.strip():
                yield json.loads(line)
    else:
        with io.TextIOWrapper(file, encoding="utf-8-sig", newline="") as text:
            reader = csv.DictReader(text)
            if reader.fieldnames is None or len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise InvalidArchive("CSV requires unique column headers")
            yield from reader


def import_dataset(store: Store, file, fmt: str, name: str) -> str:
    dataset_id = uuid4().hex
    try:
        with store.write() as db:
            db.execute("INSERT INTO datasets(id,job_id,name,created_at) VALUES (?, NULL, ?, ?)", (dataset_id, name, now()))
            for index, record in enumerate(imported_records(file, fmt), start=1):
                if index > MAX_ROWS:
                    raise InvalidArchive("Import exceeded the record limit")
                identity = hashlib.sha256(f"{dataset_id}:{index}".encode()).hexdigest()
                data = dump(validate_record(record))
                db.execute("INSERT INTO records(dataset_id, identity, data) VALUES (?, ?, ?)", (dataset_id, identity, data))
    except InvalidArchive:
        raise
    except (ValueError, csv.Error, RecursionError) as exc:
        raise InvalidArchive("Invalid import data") from exc
    return dataset_id
