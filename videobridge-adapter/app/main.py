import json
import time
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .client import VideoBridgeClient, VideoBridgeError


app = FastAPI(title="VideoBridge Adapter")

SEEDANCE_MODELS = {
    "seedance-2-0",
    "seedance-2-0-fast",
    "seedance-2-0-mini",
    "dreamina-seedance-2-5-260628",
    "dreamina-seedance-2-5-flash-261115",
}
MINIMAX_VIDEO_MODELS = {"MiniMax-H3", "MiniMax-H3-Highspeed", "MiniMax-H3-Lite", "MiniMax-H3-Max"}
KLING_VIDEO_MODELS = {"kling-4.0", "kling-4.0-flash"}
WAN_MODELS = {"wan3-prime-pro", "wan3-prime", "wan3-stand-pro", "wan3-stand"}
SEEDREAM_MODELS = {
    "dola-seedream-5-5-261028",
    "seedream-5-0-pro-260628",
    "seedream-5-0-lite-260128",
    "seedream-4-5-251128",
}
MINIMAX_IMAGE_MODELS = {"MiniMax-H3-Image", "MiniMax-H3-Image-Highspeed"}
KLING_IMAGE_MODELS = {"kling-image-4.0"}


class ArkContent(BaseModel):
    type: Literal["text"]
    text: str


class VideoRequest(BaseModel):
    model: str
    content: list[ArkContent]
    duration: int | str | None = None
    resolution: str | None = None
    ratio: str | None = None
    generate_audio: bool = False


class ImageRequest(BaseModel):
    model: str
    prompt: str
    size: str
    output_format: str | None = None
    resolution: str | None = None


class SpeechRequest(BaseModel):
    model: Literal["seed-audio-1.0"]
    input: str = Field(min_length=1)
    response_format: Literal["mp3"] = "mp3"


def error_body(message: str, error_type: str = "upstream_error") -> dict:
    return {"error": {"message": message, "type": error_type}}


@app.exception_handler(VideoBridgeError)
async def videobridge_error_handler(_: Request, exc: VideoBridgeError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.message, exc.error_type),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    details = "; ".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
        for error in exc.errors()
    )
    return JSONResponse(
        status_code=422,
        content=error_body(details, "invalid_request_error"),
    )


def require_token(authorization: Annotated[str | None, Header()] = None) -> str:
    if not authorization:
        raise VideoBridgeError(401, "Missing Authorization Bearer token", "authentication_error")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token.strip():
        raise VideoBridgeError(401, "Missing Authorization Bearer token", "authentication_error")
    return token.strip()


def create_client(token: str) -> VideoBridgeClient:
    return VideoBridgeClient(token)


def without_none(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if value is not None}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v3/contents/generations/tasks")
async def create_video_task(body: VideoRequest, token: Annotated[str, Depends(require_token)]):
    prompt = "\n".join(part.text for part in body.content)
    base = without_none({
        "model": body.model,
        "prompt": prompt,
        "resolution": body.resolution,
        "duration": body.duration,
        "ratio": body.ratio,
    })

    if body.model in SEEDANCE_MODELS:
        path = "/api/tasks/generation"
        payload = base | {"generateAudio": body.generate_audio, "videoTaskType": "reference"}
    elif body.model in MINIMAX_VIDEO_MODELS:
        path = "/api/tasks/minimax-generation"
        payload = base
    elif body.model in KLING_VIDEO_MODELS:
        path = "/api/tasks/kling-generation"
        payload = base | {"audio": "native", "references": []}
    elif body.model in WAN_MODELS:
        path = "/api/tasks/wan"
        payload = base | {"audio": False}
    else:
        raise VideoBridgeError(400, f"Unsupported video model: {body.model}", "invalid_request_error")

    async with create_client(token) as client:
        task_id = await client.submit(path, payload)
    return {"id": task_id}


@app.get("/api/v3/contents/generations/tasks/{task_id}")
async def get_video_task(task_id: str, token: Annotated[str, Depends(require_token)]):
    async with create_client(token) as client:
        data = await client.get_task(task_id)

    try:
        step = int(data.get("step"))
    except (TypeError, ValueError) as exc:
        raise VideoBridgeError(502, "Upstream response has an invalid task step") from exc

    if step == 0:
        return {"id": task_id, "status": "queued"}
    if step == 1:
        return {"id": task_id, "status": "running"}
    if step == 3:
        return {
            "id": task_id,
            "status": "failed",
            "error": {"message": str(data.get("error") or "Upstream task failed")},
        }
    if step != 2:
        raise VideoBridgeError(502, "Upstream response has an unknown task step")

    video_url = data.get("cdnUrl") or data.get("videoUrl")
    if not video_url:
        raise VideoBridgeError(502, "Upstream response is missing video URL")
    return {
        "id": task_id,
        "status": "succeeded",
        "content": {"video_url": video_url},
        "usage": {},
    }


@app.post("/api/v3/images/generations")
async def generate_image(body: ImageRequest, token: Annotated[str, Depends(require_token)]):
    if body.model in SEEDREAM_MODELS:
        payload = without_none({
            "model": body.model,
            "prompt": body.prompt,
            "size": body.size,
            "outputFormat": body.output_format,
        })
    elif body.model in MINIMAX_IMAGE_MODELS:
        payload = without_none({
            "model": body.model,
            "prompt": body.prompt,
            "size": "auto",
            "resolution": body.resolution or body.size,
            "aspectRatio": "16:9",
            "outputFormat": body.output_format,
        })
    elif body.model in KLING_IMAGE_MODELS:
        payload = {
            "model": body.model,
            "prompt": body.prompt,
            "resolution": body.resolution or body.size,
            "aspectRatio": "16:9",
            "resultType": "single",
            "n": 1,
        }
    else:
        raise VideoBridgeError(400, f"Unsupported image model: {body.model}", "invalid_request_error")

    async with create_client(token) as client:
        task_id = await client.submit("/api/tasks/image-generation", payload)
        data = await client.poll_task(task_id)

    image_urls = data.get("imageUrls")
    if not isinstance(image_urls, list):
        raise VideoBridgeError(502, "Upstream response is missing imageUrls")
    return {
        "created": int(time.time()),
        "model": body.model,
        "data": [{"url": url} for url in image_urls],
        "usage": {"generated_images": len(image_urls)},
    }


@app.post("/v1/audio/speech")
async def generate_speech(body: SpeechRequest, token: Annotated[str, Depends(require_token)]):
    async with create_client(token) as client:
        task_id = await client.submit(
            "/api/tasks/audio-generation",
            {"textPrompt": body.input, "audioConfig": {"format": "mp3"}},
        )
        data = await client.poll_task(task_id)
        audio_ids = data.get("audioIds")
        # Live tasks return audioIds as a JSON-encoded string containing URLs,
        # while older responses may contain an actual list of asset IDs.
        if isinstance(audio_ids, str):
            try:
                audio_ids = json.loads(audio_ids)
            except json.JSONDecodeError as exc:
                raise VideoBridgeError(502, "Upstream response has invalid audioIds") from exc
        if not isinstance(audio_ids, list) or not audio_ids:
            raise VideoBridgeError(502, "Upstream response is missing audioIds")
        first_audio = str(audio_ids[0])
        audio_url = first_audio if first_audio.startswith(("https://", "http://")) else await client.get_asset_url(first_audio)
        audio = await client.download(audio_url)
    return Response(content=audio, media_type="audio/mpeg")
