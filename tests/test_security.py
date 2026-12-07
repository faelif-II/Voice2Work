from fastapi.testclient import TestClient
from app import app


def test_access(monkeypatch):
    monkeypatch.delenv("VOICE2WORK_PASSWORD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    local = TestClient(app, base_url="http://localhost")
    remote = TestClient(app, base_url="https://example.org")
    assert local.get("/api/settings").status_code == 200
    assert remote.get("/api/settings").status_code == 403
    assert local.post("/api/events/clear", headers={"Origin": "https://example.org"}).status_code == 403
    bad = local.post("/api/plan/generate", json={"gemini_api_key": "private-marker"})
    assert bad.status_code == 422 and "private-marker" not in bad.text
    monkeypatch.setenv("VOICE2WORK_PASSWORD", "test-only")
    assert remote.get("/api/settings").status_code == 401
    assert remote.get("/api/settings", auth=("owner", "wrong")).status_code == 401
    assert remote.get("/api/settings", auth=("owner", "test-only")).status_code == 200
