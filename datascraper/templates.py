"""Versioned exchange format for saved built-in Actor configurations."""

import json
import math
import re
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from .actors import BUILTIN_ACTOR_IDS
from .automation import SavedInput

MAX_TEMPLATE_BYTES = 256 * 1024
LOCAL_AUTH_FIELDS = {"browser_session", "secret_headers", "headers"}
LOCAL_DATA_FIELDS = {"reference_dataset_id", "target_subcategory", "target_count"}
ABSOLUTE_PATH = re.compile(
    r"^(?:[a-z]:|~)?[/\\]|(?<![\w])(?:[a-z]:[/\\]|\\\\|file:[/\\])"
    r"|(?<![\w.])/(?:home|users|mnt/[a-z]/users|private/var|var/lib|tmp)/",
    re.IGNORECASE,
)
HTTP_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
CREDENTIAL_TEXT = re.compile(
    r"-----BEGIN [^\n]*PRIVATE KEY-----|\bBearer\s+[\w.\-+/=]{8,}"
    r"|\b(?:authorization|cookie|password|api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*\S+"
    r"|\bDATASCRAPER_SECRET_[A-Z0-9_]+\b",
    re.IGNORECASE,
)


class InvalidTemplate(ValueError):
    pass


class ActorTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["datascraper.actor-config"]
    version: int = Field(strict=True, ge=1, le=1)
    configuration: SavedInput


def checked_fields(configuration: SavedInput) -> None:
    if configuration.actor_id not in BUILTIN_ACTOR_IDS:
        raise InvalidTemplate("Portable templates require a built-in Actor")
    values = configuration.input
    if any(values.get(name) for name in LOCAL_AUTH_FIELDS):
        raise InvalidTemplate("Configure headers and browser or API credentials in the saved configuration after import")
    if any(values.get(name) is not None for name in LOCAL_DATA_FIELDS):
        raise InvalidTemplate("Templates cannot use a local dataset reference or its collection settings")
    if values.get("query_parameters") or values.get("json_body"):
        raise InvalidTemplate("Add endpoint query parameters and JSON request bodies in the local saved configuration")
    check_literals(configuration.model_dump(mode="json"))


def check_literals(value: JsonValue) -> None:
    if isinstance(value, dict):
        for name, item in value.items():
            check_literals(name)
            check_literals(item)
    elif isinstance(value, list):
        for item in value:
            check_literals(item)
    elif isinstance(value, float) and not math.isfinite(value):
        raise InvalidTemplate("Template JSON must use finite numbers")
    elif isinstance(value, str):
        text = unquote(value).strip()
        if ABSOLUTE_PATH.search(HTTP_URL.sub("", text)):
            raise InvalidTemplate("Templates cannot contain absolute filesystem paths")
        if CREDENTIAL_TEXT.search(text):
            raise InvalidTemplate("Templates cannot contain credential material")
        for url in HTTP_URL.findall(text):
            try:
                parts = urlsplit(url)
            except ValueError:
                raise InvalidTemplate("Template contains an invalid URL") from None
            if parts.username is not None or parts.query or parts.fragment:
                raise InvalidTemplate("Use URLs without credentials, query strings or fragments in portable templates")


def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise InvalidTemplate("Template JSON contains a duplicate key")
    return data


def invalid_constant(_value: str):
    raise InvalidTemplate("Template JSON must use finite numbers")


def read_template(raw: bytes) -> SavedInput:
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
        template = ActorTemplate.model_validate(data)
    except ValidationError:
        raise InvalidTemplate("Expected a DataScraper Actor template with version 1 and a saved configuration") from None
    except InvalidTemplate:
        raise
    except (ValueError, RecursionError):
        raise InvalidTemplate("Template must be a valid UTF-8 JSON file") from None
    checked_fields(template.configuration)
    return template.configuration


def export_template(saved: dict) -> bytes:
    configuration = SavedInput(
        name=saved["name"], actor_id=saved["actor_id"], dataset_name=saved["dataset_name"],
        input={name: value for name, value in saved["input"].items() if name not in LOCAL_AUTH_FIELDS},
    )
    checked_fields(configuration)
    data = ActorTemplate(format="datascraper.actor-config", version=1, configuration=configuration)
    encoded = (data.model_dump_json(indent=2, exclude_none=True) + "\n").encode("utf-8")
    if len(encoded) > MAX_TEMPLATE_BYTES:
        raise InvalidTemplate("Template exceeds the 256 KiB limit")
    return encoded
