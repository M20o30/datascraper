"""Image extraction and content-addressed local storage."""

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import Field

from .actor_core import CrawlInput, Extraction, Page, clean, link_url, meta

FORMATS = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/avif": "avif"}
ASSET_PATH = re.compile(r"images/([0-9a-f]{64})\.(jpg|png|gif|webp|avif)")


class ImageInput(CrawlInput):
    download_images: bool = False
    max_image_bytes: int = Field(2 * 1024 * 1024, ge=1024, le=5 * 1024 * 1024)
    max_images_per_page: int = Field(20, ge=1, le=100)


def image_signature(content: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff") and content.rfind(b"\xff\xd9") > 2
    if mime == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR" and b"IEND" in content[-20:]
    if mime == "image/gif":
        return content.startswith((b"GIF87a", b"GIF89a")) and len(content) >= 14 and content.endswith(b";")
    if mime == "image/webp":
        return content.startswith(b"RIFF") and content[8:16] in {b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"}
    return mime == "image/avif" and content[4:8] == b"ftyp" and content[8:12] in {b"avif", b"avis"}


class ImageStorageLimit(ValueError):
    pass


def save_image(root: Path, data: bytes, mime: str, limit: int, remaining: int | None = None,
               has_hash: Callable[[str], bool] | None = None) -> dict:
    if mime not in FORMATS or not image_signature(data, mime):
        raise ValueError("Unsupported image MIME type or file signature")
    if len(data) > limit:
        raise ValueError("Image exceeded the configured size limit")
    digest = hashlib.sha256(data).hexdigest()
    if remaining is not None and len(data) > remaining and not (has_hash and has_hash(digest)):
        raise ImageStorageLimit("Job reached its image storage limit")
    relative = f"images/{digest}.{FORMATS[mime]}"
    destination = root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        if not image_file_matches(destination, digest, len(data)):
            raise ValueError("Existing image failed its checksum")
    else:
        temporary = None
        try:
            with NamedTemporaryFile(dir=destination.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(destination)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
    return {"local_image_path": relative, "sha256": digest, "mime_type": mime, "size_bytes": len(data)}


def image_file_matches(path: Path, digest: str, size: int) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == digest


def collect_images(page: Page, config: ImageInput) -> Extraction:
    candidates = {}
    reference = page.soup.select_one('[rel~="license"][href]')
    license_url = link_url(page.url, reference["href"]) if reference else meta(page.soup, "dc.rights")
    if page.mime in FORMATS:
        candidates[page.url] = None
    else:
        for node in page.soup.select("img[src],img[data-src],img[data-original]", limit=1000):
            if len(candidates) >= config.max_images_per_page:
                break
            src = node.get("data-src") or node.get("data-original") or node.get("src")
            if isinstance(src, str) and (url := link_url(page.url, src)):
                candidates.setdefault(url, clean(node.get("alt", ""), 1000))
    records = [(f"{page.url}#{url}", page.provenance() | {
        "image_url": url, "product_url": page.url if page.mime not in FORMATS else None, "alt_text": alt,
        "license": license_url, "download_status": "pending" if config.download_images else "metadata_only",
    }) for url, alt in candidates.items()]
    following = []
    for node in page.soup.select('a[href]', limit=1000):
        if url := link_url(page.url, node["href"]):
            following.append(url)
    return Extraction(records, list(dict.fromkeys(following)))
