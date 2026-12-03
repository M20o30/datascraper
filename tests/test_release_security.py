from io import BytesIO
from zipfile import ZIP_BZIP2, ZipFile

from fastapi.testclient import TestClient

from datascraper.api import create_app


def test_local_browser_policy(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        response = client.get("/api/health").raise_for_status()
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"

        for headers in ({"Origin": "https://example.org"}, {"Sec-Fetch-Site": "cross-site"}):
            denied = client.patch("/api/settings", json={"request_timeout_seconds": 15}, headers=headers)
            assert denied.status_code == 403
        allowed = client.patch("/api/settings", json={"request_timeout_seconds": 15},
                               headers={"Origin": "http://127.0.0.1:5173"})
        assert allowed.raise_for_status().json()["request_timeout_seconds"] == 15
        assert client.get("/api/health", headers={"Host": "example.org"}).status_code == 400


def test_backup_uses_supported_compression(tmp_path):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_BZIP2) as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("records.jsonl", "")
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        response = client.post("/api/datasets/verify", content=stream.getvalue())
        assert response.status_code == 422
        assert "stored or deflated" in response.json()["detail"]

def test_http_release_scope(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8000") as client:
        library = client.get("/api/actors").raise_for_status().json()
        builtins = [actor for actor in library if actor["origin"] == "built_in"]
        assert len(builtins) == 7
        for actor in builtins:
            assert actor["modes"] == ["http"]
            response = client.post("/api/jobs", json={
                "actor_id": actor["id"],
                "input": {"start_urls": ["https://example.org"], "mode": "browser"},
            })
            assert response.status_code == 422
            assert client.get(f"/api/actors/{actor['id']}/schema").status_code == 200
