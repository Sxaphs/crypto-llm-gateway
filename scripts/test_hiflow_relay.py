# -*- coding: utf-8 -*-
"""End-to-end hiflow test through the local public New API gateway."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.config import load_new_api_config
from lib.newapi import NewApiClient

MODEL = "doubao-seedance-2-0-260128"
PUBLIC_BASE = os.environ.get("RELAY_PUBLIC_BASE_URL", "https://localhost").rstrip("/")
EXPECTED_QUOTA = 125000
EVIDENCE = Path(__file__).resolve().parents[1] / "acceptance" / "evidence"


def request(method: str, path: str, token: str, payload=None, timeout: int = 120):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        PUBLIC_BASE + path,
        data=body,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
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
            data = {"raw": raw[:1500]}
        return exc.code, data


def main() -> None:
    cfg = load_new_api_config()
    admin = NewApiClient(
        cfg.base_url,
        basic_auth_username=cfg.basic_auth_username,
        basic_auth_password=cfg.basic_auth_password,
    )
    admin.connect(cfg.admin_username, cfg.admin_password)
    quota_before = int((admin.get_user(admin.user_id) or {}).get("quota", 0))
    name = f"hiflow-relay-{int(time.time())}"
    admin.create_token(name, unlimited_quota=True)
    token_id = next(
        int(item["id"])
        for item in admin.list_tokens()
        if item.get("name") == name
    )
    token = admin.get_token_key(token_id)

    task_id = os.environ.get("RELAY_TASK_ID", "")
    if task_id:
        quota_before = None
        code = 200
    else:
        code, body = request(
            "POST",
            "/v1/video/generations",
            token,
            {
                "model": MODEL,
                "prompt": "A small red cube rotating on a white background.",
                "seconds": "5",
                "resolution": "480p",
            },
        )
        print("submit_http", code, flush=True)
        print("submit", json.dumps(body, ensure_ascii=False)[:2000], flush=True)
        if code != 200:
            raise SystemExit(1)
        task_id = str(body.get("id") or body.get("task_id") or "")
        if not task_id:
            raise RuntimeError("missing task id")

    final = {}
    deadline = time.time() + 600
    while time.time() < deadline:
        code, final = request("GET", f"/v1/video/generations/{task_id}", token, timeout=60)
        task = final.get("data") if isinstance(final.get("data"), dict) else final
        status = str(task.get("status", ""))
        print("poll", code, status, flush=True)
        if status.lower() in {"completed", "succeeded", "success", "failed", "failure", "expired", "cancelled"}:
            break
        time.sleep(5)

    video_url = str(
        task.get("result_url")
        or (task.get("content") or {}).get("video_url")
        or task.get("url")
        or ""
    )
    quota_after = int((admin.get_user(admin.user_id) or {}).get("quota", 0))
    quota_delta = None if quota_before is None else quota_before - quota_after
    detail = {
        "task_id": task_id,
        "status": task.get("status"),
        "video_url": video_url,
        "quota_before": quota_before,
        "quota_after": quota_after,
        "quota_delta": quota_delta,
        "task_quota": task.get("quota"),
        "expected_quota": EXPECTED_QUOTA,
        "model": MODEL,
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    evidence_path = EVIDENCE / "hiflow-relay-result.json"
    evidence_path.write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(detail, ensure_ascii=False, indent=2), flush=True)
    if code != 200 or status.lower() not in {"completed", "succeeded", "success"}:
        raise SystemExit(1)
    if not video_url:
        raise RuntimeError("missing video URL")
    if quota_delta is not None and quota_delta != EXPECTED_QUOTA:
        raise RuntimeError("quota delta does not match model price")
    if quota_delta is None and int(task.get("quota") or 0) != EXPECTED_QUOTA:
        raise RuntimeError("task quota does not match model price")
    with urllib.request.urlopen(video_url, timeout=60) as response:
        video_path = EVIDENCE / "hiflow-relay-result.mp4"
        video_path.write_bytes(response.read())
    print("video_file", video_path)
    print("PASS")


if __name__ == "__main__":
    main()
