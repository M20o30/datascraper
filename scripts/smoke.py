"""Run one bounded job per permitted practice website against the running API."""

import json
import time

import httpx


def smoke():
    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False) as client:
        client.get("/api/health").raise_for_status()
        for site, mode in (("https://books.toscrape.com/", "http"), ("https://quotes.toscrape.com/", "browser")):
            response = client.post("/api/jobs", json={
                "actor_id": "website", "dataset_name": "Practice site smoke test",
                "input": {"start_urls": [site], "mode": mode, "max_pages": 1, "max_depth": 0},
            })
            response.raise_for_status()
            job = response.json()
            deadline = time.monotonic() + 85
            while job["status"] in {"QUEUED", "RUNNING"} and time.monotonic() < deadline:
                time.sleep(0.5)
                response = client.get(f"/api/jobs/{job['id']}")
                response.raise_for_status()
                job = response.json()
            logs = client.get(f"/api/jobs/{job['id']}/logs").json()
            print(json.dumps({"site": site, "mode": mode, "status": job["status"], "metrics": job["metrics"],
                              "messages": [entry["message"] for entry in logs]}), flush=True)


if __name__ == "__main__":
    smoke()
