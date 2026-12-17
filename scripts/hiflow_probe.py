# -*- coding: utf-8 -*-
"""Small live probe for the user-supplied hiflow test key.

The key is read only from HIFLOW_KEY and is never printed or persisted.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://video.example.invalid"
MODEL = os.environ.get("HIFLOW_MODEL", "dreamina-seedance-2-0-260128")
KEY = os.environ.get("HIFLOW_KEY", "")
EVIDENCE = Path(__file__).resolve().parents[1] / "acceptance" / "evidence"


def request(method: str, path: str, payload=None, timeout: int = 120):
    if not KEY:
        raise RuntimeError("HIFLOW_KEY is required")
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + path,
        data=body,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + KEY,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"raw": raw[:1000]}
        return exc.code, data


def show_models() -> None:
    code, body = request("GET", "/v1/models")
    print("HTTP", code)
    if code != 200:
        print(json.dumps(body, ensure_ascii=False)[:1500])
        raise SystemExit(1)
    items = body.get("data") or []
    ids = [str(item.get("id", "")) for item in items]
    matched = [item for item in ids if "seedance" in item.lower() or "dreamina" in item.lower()]
    print("model_count", len(ids))
    print("seedance_models", json.dumps(matched, ensure_ascii=False))


def show_chat() -> None:
    code, body = request(
        "POST",
        "/v1/chat/completions",
        {"model": "gemini-3.5-flash", "messages": [{"role": "user", "content": "Say hello in one sentence."}]},
    )
    print("HTTP", code)
    if code == 200:
        choices = body.get("choices") or []
        if choices:
            print((choices[0].get("message") or {}).get("content", ""))
        print("usage", json.dumps(body.get("usage") or {}, ensure_ascii=False))
    else:
        print(json.dumps(body, ensure_ascii=False)[:1500])
        raise SystemExit(1)


def video(mode: str) -> None:
    if mode in {"native", "vendor"}:
        prefix = "/doubao" if mode == "native" else ""
        submit_path = prefix + "/api/v3/contents/generations/tasks"
        query_path = prefix + "/api/v3/contents/generations/tasks/"
        payload = {
            "model": MODEL,
            "content": [{"type": "text", "text": "A small red cube rotating on a white background."}],
            "duration": 5,
            "resolution": "480p",
        }
    else:
        submit_path = "/v1/video/generations"
        query_path = "/v1/video/generations/"
        payload = {
            "model": MODEL,
            "prompt": "A small red cube rotating on a white background.",
            "seconds": "5",
            "resolution": "480p",
        }
    code, body = request("POST", submit_path, payload)
    print("submit_http", code, flush=True)
    print("submit", json.dumps(body, ensure_ascii=False)[:2000], flush=True)
    if code != 200:
        raise SystemExit(1)
    task_id = str(body.get("id") or body.get("task_id") or "")
    if not task_id:
        raise RuntimeError("submit response has no task id")
    final = {}
    deadline = time.time() + 600
    while time.time() < deadline:
        code, final = request("GET", query_path + task_id, timeout=60)
        task = final.get("data") if isinstance(final.get("data"), dict) else final
        status = str(task.get("status", ""))
        print("poll", code, status, flush=True)
        if status.lower() in {"completed", "succeeded", "success", "failed", "failure", "expired", "cancelled"}:
            break
        time.sleep(5)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    target = EVIDENCE / f"hiflow-{mode}-video.json"
    target.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
    print("final", json.dumps(final, ensure_ascii=False)[:2500])
    print("evidence", target)
    if code != 200 or status.lower() not in {"completed", "succeeded", "success"}:
        raise SystemExit(1)
    video_url = str(task.get("result_url") or (task.get("content") or {}).get("video_url") or "")
    if not video_url:
        raise RuntimeError("task succeeded but has no video URL")
    print("video_url", video_url)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["models", "chat", "video", "native", "vendor"])
    args = parser.parse_args()
    if args.action == "models":
        show_models()
    elif args.action == "chat":
        show_chat()
    else:
        video(args.action)


if __name__ == "__main__":
    main()
