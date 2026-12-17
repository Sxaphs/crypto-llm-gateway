# -*- coding: utf-8 -*-
"""Configure and acceptance-test every documented VideoBridge generation model.

New API's Doubao plugin only accepts declared public model names. Each test
pool therefore maps those names to the actual VideoBridge model on the adapter.
The provider key is read only from VIDEO_BRIDGE_API_KEY and is never printed.
The relay TLS bypass is strictly for the local development CA.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from seedance_pool import admin_client, create_group_token

BASE = os.environ.get("RELAY_PUBLIC_BASE_URL", "https://localhost").rstrip("/")
ADAPTER_BASE_URL = "http://videobridge-adapter:8081"
EVIDENCE = Path(__file__).resolve().parents[1] / "acceptance" / "evidence" / "videobridge"
PROMPT = "A small red cube rotating on a white background, clean studio lighting."

S25 = "doubao-seedance-2-5-260628"
S20 = "doubao-seedance-2-0-260128"
SFAST = "doubao-seedance-2-0-fast-260128"
SMINI = "doubao-seedance-2-0-mini-260615"
S15 = "doubao-seedance-1-5-pro-251215"
S10 = "doubao-seedance-1-0-pro-250528"
S10LITE = "doubao-seedance-1-0-lite-t2v"
I5PRO = "doubao-seedream-5-0-pro-260628"
I5FLASH = "doubao-seedream-5-0-flash-260915"
I5LITE = "doubao-seedream-5-0-lite-260128"
I50 = "doubao-seedream-5-0-260128"
I45 = "doubao-seedream-4-5-251128"
I40 = "doubao-seedream-4-0-250828"

# actual model: (test group, New API public model, minimum-cost parameters)
VIDEOS = {
    "seedance-2-0": ("videobridge-seedance", S20, {"duration": 4, "resolution": "480p", "ratio": "16:9"}),
    "seedance-2-0-fast": ("videobridge-seedance", SFAST, {"duration": 4, "resolution": "480p", "ratio": "16:9"}),
    "seedance-2-0-mini": ("videobridge-seedance", SMINI, {"duration": 4, "resolution": "480p", "ratio": "16:9"}),
    "dreamina-seedance-2-5-260628": ("videobridge-seedance", S25, {"duration": 4, "resolution": "480p", "ratio": "16:9"}),
    "dreamina-seedance-2-5-flash-261115": ("videobridge-seedance", S15, {"duration": 4, "resolution": "480p", "ratio": "16:9"}),
    "MiniMax-H3": ("videobridge-minimax", S20, {"duration": 4, "resolution": "768P", "ratio": "16:9"}),
    "MiniMax-H3-Highspeed": ("videobridge-minimax", SFAST, {"duration": 4, "resolution": "768P", "ratio": "16:9"}),
    "MiniMax-H3-Lite": ("videobridge-minimax", SMINI, {"duration": 4, "resolution": "480P", "ratio": "16:9"}),
    "MiniMax-H3-Max": ("videobridge-video", S20, {"duration": 5, "resolution": "480P", "ratio": "16:9"}),
    "kling-4.0": ("videobridge-video", SFAST, {"duration": 3, "resolution": "720p", "ratio": "16:9"}),
    "kling-4.0-flash": ("videobridge-video", SMINI, {"duration": 3, "resolution": "720p", "ratio": "16:9"}),
    "wan3-prime-pro": ("videobridge-video", S25, {"duration": 2, "resolution": "1080p", "ratio": "16:9"}),
    "wan3-prime": ("videobridge-video", S15, {"duration": 2, "resolution": "480p", "ratio": "16:9"}),
    "wan3-stand-pro": ("videobridge-video", S10, {"duration": 2, "resolution": "1080p", "ratio": "16:9"}),
    "wan3-stand": ("videobridge-video", S10LITE, {"duration": 2, "resolution": "480p", "ratio": "16:9"}),
}
IMAGES = {
    "dola-seedream-5-5-261028": ("videobridge-image", I5FLASH, {"size": "1K", "output_format": "jpeg"}),
    "seedream-5-0-pro-260628": ("videobridge-image", I5PRO, {"size": "1K", "output_format": "jpeg"}),
    "seedream-5-0-lite-260128": ("videobridge-image", I5LITE, {"size": "2K", "output_format": "jpeg"}),
    "seedream-4-5-251128": ("videobridge-image", I45, {"size": "2K"}),
    "MiniMax-H3-Image": ("videobridge-image", I50, {"size": "2048x2048", "resolution": "1k", "output_format": "jpeg"}),
    "MiniMax-H3-Image-Highspeed": ("videobridge-image", I40, {"size": "1024x1024", "resolution": "1k"}),
    "kling-image-4.0": ("videobridge-kling-image", I5PRO, {"size": "2k", "resolution": "2k", "output_format": "jpeg"}),
}
AUDIO = {"seed-audio-1.0": ("videobridge-audio", "seed-audio-1.0", {"response_format": "mp3"})}
TLS = ssl._create_unverified_context()


def configure() -> None:
    key = os.environ.get("VIDEO_BRIDGE_API_KEY", "")
    if not key:
        raise RuntimeError("missing VIDEO_BRIDGE_API_KEY")
    grouped: dict[str, dict[str, str]] = defaultdict(dict)
    for actual, (group, public, _) in {**VIDEOS, **IMAGES}.items():
        grouped[group][public] = actual
    client = admin_client()
    channels = client.list_channels()
    for group, mapping in grouped.items():
        payload = {
            "name": group,
            "type": 54,
            "key": key,
            "base_url": ADAPTER_BASE_URL,
            "models": ",".join(mapping),
            "group": group,
            "model_mapping": json.dumps(mapping),
            "status": 1,
        }
        existing = next((item for item in channels if item.get("name") == group), None)
        if existing:
            payload["id"] = int(existing["id"])
            client.update_channel(payload)
        else:
            client.add_channel(payload)
        print("configured", group, "models", len(mapping), flush=True)
    audio_payload = {
        "name": "videobridge-audio",
        "type": 1,
        "key": key,
        "base_url": ADAPTER_BASE_URL,
        "models": "seed-audio-1.0",
        "group": "videobridge-audio",
        "model_mapping": "{}",
        "status": 1,
    }
    existing = next((item for item in channels if item.get("name") == "videobridge-audio"), None)
    if existing:
        audio_payload["id"] = int(existing["id"])
        client.update_channel(audio_payload)
    else:
        client.add_channel(audio_payload)
    print("configured videobridge-audio models 1", flush=True)

    options = client.get_options()
    price_option = next((item for item in options if item.get("key") == "ModelPrice"), None)
    prices = json.loads((price_option or {}).get("value") or "{}")
    for _, public, _ in [*VIDEOS.values(), *IMAGES.values(), *AUDIO.values()]:
        prices[public] = 0.01
    client.put_option("ModelPrice", json.dumps(prices, ensure_ascii=False))
    groups = set(grouped) | {"videobridge-audio"}
    for option_key in ("GroupRatio", "group_ratio_setting.group_ratio", "TopupGroupRatio"):
        option = next((item for item in options if item.get("key") == option_key), None)
        ratios = json.loads((option or {}).get("value") or "{}")
        for group in groups:
            ratios[group] = 1
        client.put_option(option_key, json.dumps(ratios, ensure_ascii=False))
    usable_option = next((item for item in options if item.get("key") == "UserUsableGroups"), None)
    usable = json.loads((usable_option or {}).get("value") or "{}")
    for group in groups:
        usable[group] = f"VideoBridge test pool {group}"
    client.put_option("UserUsableGroups", json.dumps(usable, ensure_ascii=False))


def request(method: str, path: str, token: str, payload=None, timeout: int = 120):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + path,
        data=body,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=TLS) as response:
            raw = response.read()
            content_type = response.headers.get("Content-Type", "")
            if "application/json" in content_type:
                return response.status, json.loads(raw) if raw else {}
            return response.status, {"_binary": raw, "_content_type": content_type}
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {"raw": raw[:1200].decode("utf-8", "replace")}
        return exc.code, data


def download(url: str, target: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180, context=TLS) as response:
        data = response.read()
    if len(data) < 100:
        raise RuntimeError(f"download too small: {len(data)} bytes")
    target.write_bytes(data)


def test_video(token: str, actual: str, public: str, params: dict) -> dict:
    started = time.time()
    payload = {"model": public, "content": [{"type": "text", "text": PROMPT}], **params, "generate_audio": False}
    code, body = request("POST", "/api/v3/contents/generations/tasks", token, payload)
    result = {"kind": "video", "model": actual, "public_model": public, "submit_http": code, "status": "SUBMIT_FAILED"}
    task_id = str(body.get("id") or "")
    if code != 200 or not task_id:
        result["error"] = body
        print("submit_failed", actual, code, json.dumps(body, ensure_ascii=False)[:500], flush=True)
        return result
    result["task_id"] = task_id
    print("submitted", actual, task_id, flush=True)
    final = {}
    status = ""
    deadline = started + 1200
    while time.time() < deadline:
        _, final = request("GET", f"/api/v3/contents/generations/tasks/{task_id}", token, timeout=60)
        status = str(final.get("status") or "")
        if status in {"succeeded", "failed", "expired", "cancelled"}:
            break
        time.sleep(5)
    result["status"] = status or "TIMEOUT"
    result["seconds"] = round(time.time() - started, 1)
    if status == "succeeded":
        url = str((final.get("content") or {}).get("video_url") or "")
        try:
            target = EVIDENCE / f"{actual}.mp4"
            download(url, target)
            result["file"] = str(target)
        except Exception as exc:  # noqa: BLE001
            result["download_error"] = str(exc)
    else:
        result["error"] = final.get("error") or final
    print("finished", actual, result["status"], result["seconds"], flush=True)
    return result


def test_image(token: str, actual: str, public: str, params: dict) -> dict:
    started = time.time()
    payload = {"model": public, "prompt": PROMPT, **params}
    code, body = request("POST", "/api/v3/images/generations", token, payload, timeout=1000)
    result = {"kind": "image", "model": actual, "public_model": public, "submit_http": code, "status": "FAILED"}
    entries = body.get("data") if isinstance(body.get("data"), list) else []
    urls = [str(item.get("url") or "") for item in entries if isinstance(item, dict) and item.get("url")]
    if code == 200 and urls:
        try:
            target = EVIDENCE / f"{actual}.jpg"
            download(urls[0], target)
            result["file"] = str(target)
            result["status"] = "SUCCESS"
        except Exception as exc:  # noqa: BLE001
            result["download_error"] = str(exc)
    else:
        result["error"] = body
    result["seconds"] = round(time.time() - started, 1)
    print("finished", actual, result["status"], result["seconds"], flush=True)
    return result


def test_audio(token: str, actual: str, public: str, params: dict) -> dict:
    started = time.time()
    payload = {"model": public, "input": "Hello from the VideoBridge relay acceptance test.", "voice": "alloy", **params}
    code, body = request("POST", "/v1/audio/speech", token, payload, timeout=1000)
    result = {"kind": "audio", "model": actual, "public_model": public, "submit_http": code, "status": "FAILED"}
    binary = body.get("_binary")
    if code == 200 and isinstance(binary, bytes) and len(binary) > 100:
        target = EVIDENCE / f"{actual}.mp3"
        target.write_bytes(binary)
        result["file"] = str(target)
        result["status"] = "SUCCESS"
    else:
        result["error"] = body if not binary else {"bytes": len(binary), "type": body.get("_content_type")}
    result["seconds"] = round(time.time() - started, 1)
    print("finished", actual, result["status"], result["seconds"], flush=True)
    return result


def test(kind: str, only_model: str, only_group: str, workers: int, skip_existing: bool) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    jobs = []
    if kind in {"all", "video"}:
        jobs.extend(("video", actual, *spec) for actual, spec in VIDEOS.items())
    if kind in {"all", "image"}:
        jobs.extend(("image", actual, *spec) for actual, spec in IMAGES.items())
    if kind in {"all", "audio"}:
        jobs.extend(("audio", actual, *spec) for actual, spec in AUDIO.items())
    jobs = [job for job in jobs if not only_model or job[1] == only_model]
    jobs = [job for job in jobs if not only_group or job[2] == only_group]
    if skip_existing:
        extensions = {"video": ".mp4", "image": ".jpg", "audio": ".mp3"}
        jobs = [job for job in jobs if not (EVIDENCE / f"{job[1]}{extensions[job[0]]}").exists()]
    if not jobs:
        raise RuntimeError("no matching models")
    grouped: dict[str, list] = defaultdict(list)
    for job in jobs:
        grouped[job[2]].append(job)
    runners = {"video": test_video, "image": test_image, "audio": test_audio}
    results = []
    # A single test token is reused; finish each group before switching it.
    for group, group_jobs in grouped.items():
        print("GROUP", group, "jobs", len(group_jobs), flush=True)
        token = create_group_token(group)
        with ThreadPoolExecutor(max_workers=min(workers, len(group_jobs))) as executor:
            futures = [executor.submit(runners[job[0]], token, job[1], job[3], job[4]) for job in group_jobs]
            results.extend(future.result() for future in futures)
    report = EVIDENCE / f"report-{kind}-{int(time.time())}.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    success = sum(1 for item in results if item.get("file"))
    summary = {"total": len(results), "success": success, "success_rate": f"{success / len(results) * 100:.1f}%", "report": str(report)}
    print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)
    if success != len(results):
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["configure", "test"])
    parser.add_argument("--kind", choices=["all", "video", "image", "audio"], default="all")
    parser.add_argument("--model", default="")
    parser.add_argument("--group", default="")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args()
    if args.action == "configure":
        configure()
    else:
        test(args.kind, args.model, args.group, max(1, args.workers), args.skip_existing)


if __name__ == "__main__":
    main()
