"""Run bounded public demos against an explicitly selected local DataScraper process."""

import argparse
import hashlib
import json
import time
from pathlib import Path

import httpx

TEMPLATES = Path(__file__).resolve().parents[1] / "examples" / "templates"
QUOTES = "https://quotes.toscrape.com/"


def fingerprint(client: httpx.Client, dataset_id: str, actor_id: str) -> dict:
    rows = client.get(f"/api/datasets/{dataset_id}/export/json").raise_for_status().json()
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError(f"No exportable records for {actor_id}")
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"dataset_id": dataset_id, "actor_id": actor_id, "records": len(rows), "sha256": digest}


def run_job(client: httpx.Client, actor_id: str, inputs: dict) -> dict:
    settings = inputs | {"max_pages": 1, "max_requests": 1, "max_records": 2, "max_depth": 0}
    job = client.post("/api/jobs", json={"actor_id": actor_id, "input": settings,
                                        "dataset_name": "DataScraper release demo"}).raise_for_status().json()
    deadline = time.monotonic() + 75
    while job["status"] in {"QUEUED", "RUNNING"} and time.monotonic() < deadline:
        time.sleep(0.25)
        job = client.get(f"/api/jobs/{job['id']}").raise_for_status().json()
    if job["status"] != "COMPLETED":
        raise RuntimeError(f"{actor_id} ended with {job['status']} ({job.get('end_reason') or 'timeout'})")
    return fingerprint(client, job["dataset_id"], actor_id)


def read_template(client: httpx.Client, name: str) -> dict:
    content = (TEMPLATES / name).read_bytes()
    return client.post("/api/actor-configs/import", headers={"Content-Type": "application/json"},
                       content=content).raise_for_status().json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--browser", action="store_true", help="Also collect one page in Chromium")
    parser.add_argument("--community", action="store_true", help="Also run the installed Community Quote Collector")
    parser.add_argument("--search", action="store_true", help="Also run keyword discovery against opted-in local SearXNG")
    parser.add_argument("--verify", type=Path, help="Verify a previous JSON report after restart without making source requests")
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with httpx.Client(base_url=f"http://127.0.0.1:{options.port}", trust_env=False, timeout=10) as client:
        health = client.get("/api/health").raise_for_status().json()
        panel = client.get("/").raise_for_status()
        if health.get("status") != "ok" or '<div id="root">' not in panel.text:
            raise RuntimeError("Expected a healthy server with a built dashboard")
        if options.verify:
            report = json.loads(options.verify.read_text(encoding="utf-8-sig"))
            rows = [fingerprint(client, row["dataset_id"], row["actor_id"]) for row in report["datasets"]]
            if not rows or rows != report["datasets"]:
                raise RuntimeError("Exported datasets differ from the saved verification report")
        else:
            saved = read_template(client, "structured-website.json")
            rows = [run_job(client, saved["actor_id"], saved["input"])]
            if options.browser:
                rows.append(run_job(client, "website", {"start_urls": [QUOTES], "mode": "browser"}))
            if options.community:
                rows.append(run_job(client, "community-quotes", {"start_urls": [QUOTES]}))
            if options.search:
                saved = read_template(client, "keyword-discovery.json")
                rows.append(run_job(client, saved["actor_id"], saved["input"]))
    print(json.dumps({"version": health["version"], "datasets": rows}, indent=2))


if __name__ == "__main__":
    main()
