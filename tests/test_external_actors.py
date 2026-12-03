import csv
import io
import os
import socket
import sys
import time
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread
from types import ModuleType

import pytest
import uvicorn
from fastapi.testclient import TestClient
from pydantic import BaseModel
from test_collection import poll, records

from datascraper.actors import ACTORS, BUILTIN_ACTOR_IDS, CrawlInput, load_local_actors
from datascraper.api import create_app

PACKAGE = Path(__file__).resolve().parents[1] / "examples" / "community" / "quote-collector"
MODULE = "datascraper_example_quotes"


@pytest.fixture
def quote_actor(monkeypatch):
    if find_spec(MODULE) is None:
        monkeypatch.syspath_prepend(str(PACKAGE / "src"))
    registry = dict(ACTORS)
    load_local_actors(MODULE, registry=registry)
    actor = registry["community-quotes"]
    monkeypatch.setitem(ACTORS, actor.id, actor)
    return actor


def test_loader_isolates_failed_modules_and_entries(tmp_path, quote_actor, monkeypatch, caplog):
    (tmp_path / "raises_on_import.py").write_text("raise RuntimeError('example hidden exception detail')\n")
    (tmp_path / "exits_on_import.py").write_text("raise SystemExit(5)\n")
    (tmp_path / "missing_actor_list.py").write_text("ACTORS = 42\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    mixed = ModuleType("mixed_actors")
    mixed.ACTORS = [object(), replace(quote_actor, id="website"), quote_actor, quote_actor,
                    replace(quote_actor, id="independent-quote")]
    monkeypatch.setitem(sys.modules, mixed.__name__, mixed)
    registry = {key: ACTORS[key] for key in BUILTIN_ACTOR_IDS}
    monkeypatch.setenv("DATASCRAPER_ACTOR_MODULES",
                       "https://example.org/code, missing_module, raises_on_import, exits_on_import, "
                       "missing_actor_list, mixed_actors")
    load_local_actors(registry=registry)
    assert set(registry) == BUILTIN_ACTOR_IDS | {quote_actor.id, "independent-quote"}
    assert registry["website"] is ACTORS["website"]
    assert registry[quote_actor.id] is quote_actor
    assert "duplicate Actor ID website" in caplog.text
    assert "duplicate Actor ID community-quotes" in caplog.text
    assert "expected an Actor instance" in caplog.text
    assert "missing_module (ModuleNotFoundError)" in caplog.text
    assert "raises_on_import (RuntimeError)" in caplog.text
    assert "exits_on_import (SystemExit)" in caplog.text
    assert "missing_actor_list must export ACTORS" in caplog.text
    assert "invalid module name" in caplog.text
    assert "example hidden exception detail" not in caplog.text


class UnsupportedSchema(CrawlInput):
    callback: Callable


async def async_extract(_page, _config):
    pass


@pytest.mark.parametrize(("change", "message"), [
    ({"id": "INVALID ID"}, "Actor ID must use lowercase"),
    ({"name": " "}, "display name"),
    ({"description": ""}, "description"),
    ({"sources": []}, "sources must be a nonempty tuple"),
    ({"modes": ("browser", "browser")}, "distinct http or browser"),
    ({"media_types": ("*/*",)}, "lowercase MIME types"),
    ({"model": BaseModel}, "input model must extend CrawlInput"),
    ({"model": UnsupportedSchema}, "JSON Schema generation failed"),
    ({"output": object}, "output schema must be a Pydantic model"),
    ({"extract": lambda page: page}, "accept a Page and a validated input"),
    ({"extract": async_extract}, "synchronous function"),
    ({"version": "unknown"}, "must follow PEP 440"),
    ({"requires_datascraper": "latest"}, "must follow PEP 440"),
    ({"requires_datascraper": ">=999"}, "incompatible with DataScraper"),
])
def test_invalid_declaration_is_skipped(change, message, quote_actor, monkeypatch, caplog):
    module = ModuleType("invalid_actor_declaration")
    module.ACTORS = (replace(quote_actor, **change), replace(quote_actor, id="accepted-quote"))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    registry = {}
    load_local_actors(module.__name__, registry=registry)
    assert set(registry) == {"accepted-quote"}
    assert message in caplog.text


@pytest.fixture
def quote_site():
    site_visits = []
    second_started = Event()
    hold_second = Event()
    release = Event()
    first_page = (PACKAGE / "tests" / "fixtures" / "quotes.html").read_bytes()
    second_page = (b'<div class="quote"><span class="text">Learn by making.</span><span class="author">Ada</span></div>'
                   b'<div class="quote"><span class="text">Ask good questions.</span><span class="author">Sam</span></div>')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            site_visits.append(self.path)
            media_type = "text/html"
            if self.path == "/robots.txt":
                body, media_type = b"User-agent: *\nDisallow: /private/\n", "text/plain"
            elif self.path == "/page/2/":
                if hold_second.is_set():
                    second_started.set()
                    release.wait(10)
                body = second_page
            elif self.path == "/redirect/":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/")
                self.end_headers()
                return
            else:
                body = first_page
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with suppress(OSError):
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = ("http", "127.0.0.1", server.server_port)
            yield f"http://127.0.0.1:{server.server_port}", origin, site_visits, hold_second, second_started, release
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


@pytest.fixture
def actor_client(tmp_path, quote_site, quote_actor):
    with TestClient(create_app(tmp_path, fixture_origin=quote_site[1]), base_url="http://localhost") as client:
        yield client


def start_quote_job(client, quote_site, actor_id="community-quotes", path="/", **settings):
    inputs = {"start_urls": [quote_site[0] + path], "request_delay": 0.2, **settings}
    response = client.post("/api/jobs", json={"actor_id": actor_id, "input": inputs})
    assert response.status_code == 202, response.text
    return response.json()["id"]


def test_external_actor_schema_job_dedup_and_export(actor_client, quote_site, quote_actor, monkeypatch):
    actors = {actor["id"]: actor for actor in actor_client.get("/api/actors").json()}
    assert BUILTIN_ACTOR_IDS <= actors.keys()
    assert all(actors[key]["origin"] == "built_in" for key in BUILTIN_ACTOR_IDS)
    external = actors[quote_actor.id]
    assert external["origin"] == "custom" and external["version"] == "1.0.0"
    assert external["requires_datascraper"] == ">=1.0.0,<2"
    schema = actor_client.get(f"/api/actors/{quote_actor.id}/schema").json()
    assert schema["input"]["properties"]["quote_selector"]["default"] == ".quote"
    assert schema["output"]["properties"]["author"]["type"] == "string"
    invalid = {"actor_id": quote_actor.id, "input": {"start_urls": [quote_site[0]], "text_selector": "["}}
    assert actor_client.post("/api/jobs", json=invalid).status_code == 422
    http_only = replace(quote_actor, id="http-only", model=CrawlInput)
    monkeypatch.setitem(ACTORS, http_only.id, http_only)
    invalid_mode = {"actor_id": http_only.id, "input": {"start_urls": [quote_site[0]], "mode": "browser"}}
    response = actor_client.post("/api/jobs", json=invalid_mode)
    assert response.status_code == 422 and "http" in response.text
    job = poll(actor_client, start_quote_job(actor_client, quote_site, max_pages=2))
    assert job["status"] == "COMPLETED"
    assert job["metrics"]["duplicate_records"] == 1 and job["metrics"]["quotes_skipped"] == 1
    assert [row["author"] for row in records(actor_client, job)] == ["Ada", "Sam"]
    response = actor_client.get(f"/api/datasets/{job['dataset_id']}/export/csv").raise_for_status()
    assert [row["author"] for row in csv.DictReader(io.StringIO(response.text))] == ["Ada", "Sam"]


def test_external_actor_obeys_limits_robots_and_redirect_policy(actor_client, quote_site):
    job = poll(actor_client, start_quote_job(actor_client, quote_site, max_requests=1, max_records=1))
    assert job["status"] == "COMPLETED" and job["metrics"]["unique_records"] == 1
    assert "/page/2/" not in quote_site[2]
    for path in ("/private/", "/redirect/"):
        blocked = poll(actor_client, start_quote_job(actor_client, quote_site, path=path, max_requests=1))
        assert blocked["status"] == "BLOCKED", blocked
    assert "/private/" not in quote_site[2]


def test_bad_external_output_fails_the_request_and_worker_can_continue(actor_client, quote_site, quote_actor, monkeypatch):
    bad_actor = replace(quote_actor, id="invalid-output", extract=lambda _page, _config: None)
    monkeypatch.setitem(ACTORS, bad_actor.id, bad_actor)
    job = poll(actor_client, start_quote_job(actor_client, quote_site, actor_id=bad_actor.id, max_pages=1))
    assert job["status"] == "FAILED" and job["metrics"]["failed_requests"] == 1
    logs = actor_client.get(f"/api/jobs/{job['id']}/logs").raise_for_status().json()
    assert any(entry["message"] == "Actor extract() must return an Extraction" for entry in logs)
    assert poll(actor_client, start_quote_job(actor_client, quote_site, max_pages=1))["status"] == "COMPLETED"


def test_external_actor_cancel_disable_and_resume(actor_client, quote_site, quote_actor, monkeypatch):
    _, _, _, hold_second, second_started, release = quote_site
    hold_second.set()
    identifier = start_quote_job(actor_client, quote_site, max_pages=2)
    assert second_started.wait(10)
    actor_client.post(f"/api/jobs/{identifier}/cancel").raise_for_status()
    cancelled = poll(actor_client, identifier)
    assert cancelled["status"] == "CANCELLED" and len(records(actor_client, cancelled)) == 1
    monkeypatch.delitem(ACTORS, quote_actor.id)
    assert actor_client.post(f"/api/jobs/{identifier}/resume").status_code == 409
    assert actor_client.get(f"/api/jobs/{identifier}").json()["status"] == "CANCELLED"
    monkeypatch.setitem(ACTORS, quote_actor.id, quote_actor)
    release.set()
    actor_client.post(f"/api/jobs/{identifier}/resume").raise_for_status()
    resumed = poll(actor_client, identifier)
    assert resumed["status"] == "COMPLETED" and resumed["dataset_id"] == cancelled["dataset_id"]
    assert [row["author"] for row in records(actor_client, resumed)] == ["Ada", "Sam"]


@pytest.mark.skip(reason="Browser automation is withheld from v1.0.0")
def test_external_actor_dashboard_runs_and_opens_dataset(tmp_path, quote_site, quote_actor, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    if not Path("frontend/dist/index.html").is_file():
        pytest.skip("Build the production dashboard before its end-to-end test")
    app = create_app(tmp_path, fixture_origin=quote_site[1])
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
            if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH") and Path(".tools/playwright").is_dir():
                monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", os.path.abspath(".tools/playwright"))
            with sync_playwright() as playwright, closing(playwright.chromium.launch()) as browser:
                page = browser.new_page(base_url=f"http://127.0.0.1:{port}")
                page.goto("/")
                page.get_by_role("button", name="New collection").click()
                expect(page.get_by_role("heading", name="Custom developer Actors")).to_be_visible()
                card = page.get_by_role("article").filter(has_text=quote_actor.name)
                expect(card.get_by_text("Trusted local Python", exact=False)).to_be_visible()
                card.get_by_role("button", name="Configure").click()
                page.get_by_label("Starting URLs").fill(quote_site[0])
                expect(page.get_by_label("Quote text selector")).to_have_value(".text")
                page.get_by_label("Maximum pages").fill("1")
                page.get_by_role("button", name="Run Actor").click()
                expect(page.locator(".status")).to_have_text("completed", timeout=15000)
                page.get_by_role("button", name="View dataset").click()
                expect(page.get_by_role("cell", name="Learn by making.", exact=True)).to_be_visible()
        finally:
            server.should_exit = True
            thread.join(10)
    assert not thread.is_alive()
