import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.client import VideoBridgeClient


TEST_TOKEN = "unit-test-credential"
AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture
def mock_upstream(monkeypatch):
    def install(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(
            main,
            "create_client",
            lambda token: VideoBridgeClient(token, transport=transport),
        )

    return install


def api_result(data=None, code=200, message="ok"):
    return {"code": code, "data": data or {}, "message": message}


def video_body(model):
    return {
        "model": model,
        "content": [{"type": "text", "text": "a test prompt"}],
        "duration": 5,
        "resolution": "1080p",
        "ratio": "16:9",
        "generate_audio": True,
    }


@pytest.mark.parametrize(
    ("model", "path", "extra"),
    [
        (
            "seedance-2-0",
            "/api/tasks/generation",
            {"generateAudio": True, "videoTaskType": "reference"},
        ),
        ("MiniMax-H3", "/api/tasks/minimax-generation", {}),
        (
            "kling-4.0",
            "/api/tasks/kling-generation",
            {"audio": "native", "references": []},
        ),
        ("wan3-prime", "/api/tasks/wan", {"audio": False}),
    ],
)
def test_video_submit_family_mapping(client, mock_upstream, model, path, extra):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=api_result({"uniqId": "video-1"}))

    mock_upstream(handler)
    response = client.post("/api/v3/contents/generations/tasks", json=video_body(model), headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"id": "video-1"}
    assert len(calls) == 1
    assert calls[0].url.path == path
    assert calls[0].headers["X-User-Token"] == TEST_TOKEN
    assert json.loads(calls[0].content) == {
        "model": model,
        "prompt": "a test prompt",
        "resolution": "1080p",
        "duration": 5,
        "ratio": "16:9",
        **extra,
    }


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        (0, {"id": "task-1", "status": "queued"}),
        (1, {"id": "task-1", "status": "running"}),
        (
            2,
            {
                "id": "task-1",
                "status": "succeeded",
                "content": {"video_url": "https://cdn.example/video.mp4"},
                "usage": {},
            },
        ),
        (
            3,
            {
                "id": "task-1",
                "status": "failed",
                "error": {"message": "generation failed"},
            },
        ),
    ],
)
def test_video_query_status_mapping(client, mock_upstream, step, expected):
    def handler(request):
        assert request.url.path == "/api/tasks/task-1"
        assert request.headers["X-User-Token"] == TEST_TOKEN
        return httpx.Response(200, json=api_result({
            "step": step,
            "cdnUrl": "https://cdn.example/video.mp4",
            "error": "generation failed",
        }))

    mock_upstream(handler)
    response = client.get("/api/v3/contents/generations/tasks/task-1", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == expected


def test_video_query_uses_video_url_fallback(client, mock_upstream):
    mock_upstream(lambda _: httpx.Response(200, json=api_result({
        "step": 2,
        "videoUrl": "https://cdn.example/fallback.mp4",
    })))

    response = client.get("/api/v3/contents/generations/tasks/task-2", headers=AUTH)

    assert response.json()["content"]["video_url"] == "https://cdn.example/fallback.mp4"


@pytest.mark.parametrize(
    ("model", "expected_payload"),
    [
        (
            "seedream-5-0-pro-260628",
            {
                "model": "seedream-5-0-pro-260628",
                "prompt": "draw a crab",
                "size": "2048x2048",
                "outputFormat": "png",
            },
        ),
        (
            "MiniMax-H3-Image",
            {
                "model": "MiniMax-H3-Image",
                "prompt": "draw a crab",
                "size": "auto",
                "resolution": "2K",
                "aspectRatio": "16:9",
                "outputFormat": "png",
            },
        ),
        (
            "kling-image-4.0",
            {
                "model": "kling-image-4.0",
                "prompt": "draw a crab",
                "resolution": "2K",
                "aspectRatio": "16:9",
                "resultType": "single",
                "n": 1,
            },
        ),
    ],
)
def test_image_success_and_family_mapping(client, mock_upstream, model, expected_payload):
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(200, json=api_result({"uniqId": "image-1"}))
        return httpx.Response(200, json=api_result({
            "step": 2,
            "imageUrls": ["https://cdn.example/1.png", "https://cdn.example/2.png"],
        }))

    mock_upstream(handler)
    response = client.post("/api/v3/images/generations", headers=AUTH, json={
        "model": model,
        "prompt": "draw a crab",
        "size": "2048x2048",
        "resolution": "2K",
        "output_format": "png",
    })

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["created"], int)
    assert body["model"] == model
    assert body["data"] == [
        {"url": "https://cdn.example/1.png"},
        {"url": "https://cdn.example/2.png"},
    ]
    assert body["usage"] == {"generated_images": 2}
    assert [call.url.path for call in calls] == [
        "/api/tasks/image-generation",
        "/api/tasks/image-1",
    ]
    assert json.loads(calls[0].content) == expected_payload


def test_audio_success(client, mock_upstream):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == "/api/tasks/audio-generation":
            assert json.loads(request.content) == {
                "textPrompt": "hello world",
                "audioConfig": {"format": "mp3"},
            }
            return httpx.Response(200, json=api_result({"uniqId": "audio-1"}))
        if request.url.path == "/api/tasks/audio-1":
            return httpx.Response(200, json=api_result({"step": 2, "audioIds": ["asset-1"]}))
        if request.url.path == "/api/user-assets/asset-1":
            return httpx.Response(200, json=api_result({"url": "https://cdn.example/audio.mp3"}))
        if request.url.host == "cdn.example":
            assert "X-User-Token" not in request.headers
            return httpx.Response(200, content=b"mp3-bytes")
        raise AssertionError(f"Unexpected request: {request.url}")

    mock_upstream(handler)
    response = client.post("/v1/audio/speech", headers=AUTH, json={
        "model": "seed-audio-1.0",
        "input": "hello world",
        "response_format": "mp3",
    })

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"mp3-bytes"
    assert [call.url.path for call in calls] == [
        "/api/tasks/audio-generation",
        "/api/tasks/audio-1",
        "/api/user-assets/asset-1",
        "/audio.mp3",
    ]


def test_audio_accepts_json_encoded_url_list(client, mock_upstream):
    def handler(request):
        if request.url.path == "/api/tasks/audio-generation":
            return httpx.Response(200, json=api_result({"uniqId": "audio-1"}))
        if request.url.path == "/api/tasks/audio-1":
            return httpx.Response(200, json=api_result({
                "step": 2,
                "audioIds": '["https://cdn.example/audio.mp3"]',
            }))
        if request.url.host == "cdn.example":
            assert "X-User-Token" not in request.headers
            return httpx.Response(200, content=b"mp3-bytes")
        raise AssertionError(f"Unexpected request: {request.url}")

    mock_upstream(handler)
    response = client.post("/v1/audio/speech", headers=AUTH, json={
        "model": "seed-audio-1.0",
        "input": "hello world",
        "response_format": "mp3",
    })

    assert response.status_code == 200
    assert response.content == b"mp3-bytes"


def test_missing_bearer_token(client):
    response = client.post("/api/v3/contents/generations/tasks", json=video_body("seedance-2-0"))

    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"


def test_business_error_is_sanitized(client, mock_upstream):
    mock_upstream(lambda _: httpx.Response(200, json={
        "code": 403,
        "data": {},
        "message": f"Rejected credential {TEST_TOKEN}",
    }))

    response = client.post("/api/v3/contents/generations/tasks", json=video_body("seedance-2-0"), headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["message"] == "Rejected credential [redacted]"
    assert TEST_TOKEN not in response.text


def test_upstream_http_error(client, mock_upstream):
    mock_upstream(lambda _: httpx.Response(500, text="internal details"))

    response = client.post("/api/v3/images/generations", headers=AUTH, json={
        "model": "seedream-5-0-pro-260628",
        "prompt": "draw a crab",
        "size": "1024x1024",
    })

    assert response.status_code == 502
    assert response.json() == {
        "error": {"message": "Upstream returned HTTP 500", "type": "upstream_error"}
    }


def test_connection_error(client, mock_upstream):
    def handler(request):
        raise httpx.ConnectError("connection failed", request=request)

    mock_upstream(handler)
    response = client.get("/api/v3/contents/generations/tasks/task-1", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"]["message"] == "Unable to reach upstream service"


def test_failed_image_poll_returns_ark_error(client, mock_upstream):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json=api_result({"uniqId": "image-1"}))
        return httpx.Response(200, json=api_result({"step": 3, "error": "image failed"}))

    mock_upstream(handler)
    response = client.post("/api/v3/images/generations", headers=AUTH, json={
        "model": "seedream-5-0-pro-260628",
        "prompt": "draw a crab",
        "size": "1024x1024",
    })

    assert response.status_code == 502
    assert response.json() == {
        "error": {"message": "image failed", "type": "upstream_error"}
    }


def test_healthz(client):
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
