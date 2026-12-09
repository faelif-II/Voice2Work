import io
import wave

import pytest
from fastapi.testclient import TestClient

import app as workspace
import transcriber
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


def test_loopback_proxy_requires_authentication(monkeypatch):
    monkeypatch.delenv("VOICE2WORK_PASSWORD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    local = TestClient(app, base_url="http://localhost")
    assert local.get("/api/settings", headers={"X-Forwarded-Proto": "https"}).status_code == 403


def test_request_body_limit_with_and_without_content_length(monkeypatch):
    monkeypatch.delenv("VOICE2WORK_PASSWORD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(workspace, "MAX_REQUEST_BYTES", 32)
    local = TestClient(app, base_url="http://localhost")
    oversized_json = b'{"transcript":"' + b"a" * 40 + b'"}'
    path = "/api/plan/generate"
    headers = {"Content-Type": "application/json"}
    assert local.post(path, content=oversized_json, headers=headers).status_code == 413
    assert local.post(path, content=iter([oversized_json[:20], oversized_json[20:]]), headers=headers).status_code == 413


def test_audio_multipart_and_file_have_separate_limits(monkeypatch):
    monkeypatch.delenv("VOICE2WORK_PASSWORD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(workspace, "MAX_AUDIO_UPLOAD_BYTES", 32)
    monkeypatch.setattr(workspace, "MULTIPART_OVERHEAD_BYTES", 512)
    monkeypatch.setattr(workspace, "transcribe_audio", lambda **kwargs: {"transcript": "accepted"})
    local = TestClient(app, base_url="http://localhost")
    path = "/api/transcribe"
    for size, expected in [(32, 200), (33, 413), (600, 413)]:
        response = local.post(path, files={"audio": ("clip.wav", b"a" * size, "audio/wav")},
                              data={"auto_plan": "false", "force_offline": "true"})
        assert response.status_code == expected


def test_offline_decoder_rejects_audio_over_duration_limit(monkeypatch):
    pytest.importorskip("av")
    monkeypatch.setattr(transcriber, "MAX_OFFLINE_AUDIO_SECONDS", 1)
    clip = io.BytesIO()
    with wave.open(clip, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(transcriber.OFFLINE_SAMPLE_RATE)
        audio.writeframes(bytes(4 * transcriber.OFFLINE_SAMPLE_RATE))

    with pytest.raises(transcriber.AudioDurationLimit):
        transcriber.transcribe_with_whisper(clip.getvalue())
