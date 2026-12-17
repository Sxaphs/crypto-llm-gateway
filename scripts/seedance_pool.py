# -*- coding: utf-8 -*-
"""Configure and test the temporary CN/EN Ark Seedance pools.

Secrets are read only from CN_ARK_KEY and EN_ARK_KEY and are never printed.
The relay TLS bypass is only for the local development CA.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.config import load_new_api_config
from lib.newapi import NewApiClient

POOLS = {
    "cn": {
        "name": "seedance-cn-ark",
        "base_url": "https://ark.cn-beijing.volces.com",
        "key_env": "CN_ARK_KEY",
        "models": {
            "2.5": ("doubao-seedance-2-5-260628", "ep-20261106203329-mglsq"),
            "2.0": ("doubao-seedance-2-0-260128", "ep-20261106203414-hj7lz"),
            "mini": ("doubao-seedance-2-0-mini-260615", "ep-20261106203525-rwqpb"),
            "fast": ("doubao-seedance-2-0-fast-260128", "ep-20261106203450-8pnqw"),
        },
    },
    "en": {
        "name": "seedance-en-ark",
        "base_url": "https://ark.ap-southeast.bytepluses.com",
        "key_env": "EN_ARK_KEY",
        "models": {
            "2.5": ("doubao-seedance-2-5-260628", "ep-20261106195900-zff5k"),
            "2.0": ("doubao-seedance-2-0-260128", "ep-20261106200040-bfv5r"),
            "mini": ("doubao-seedance-2-0-mini-260615", "ep-20261106200215-fn77s"),
            "fast": ("doubao-seedance-2-0-fast-260128", "ep-20261106200127-sdjm8"),
        },
    },
    "cn-flash": {
        "name": "seedance-cn-flash-ark",
        "base_url": "https://ark.cn-beijing.volces.com",
        "key_env": "CN_ARK_KEY",
        "models": {
            "2.5-flash": ("doubao-seedance-2-5-260628", "ep-20261120142204-bnbq5"),
        },
    },
    "en-flash": {
        "name": "seedance-en-flash-ark",
        "base_url": "https://ark.ap-southeast.bytepluses.com",
        "key_env": "EN_ARK_KEY",
        "models": {
            "2.5-flash": ("doubao-seedance-2-5-260628", "ep-20261123093634-wn5gg"),
        },
    },
}
EVIDENCE = Path(__file__).resolve().parents[1] / "acceptance" / "evidence" / "seedance-pool"
PUBLIC_BASE = os.environ.get("RELAY_PUBLIC_BASE_URL", "https://localhost").rstrip("/")
LOCAL_TLS = ssl._create_unverified_context()


def admin_client() -> NewApiClient:
    cfg = load_new_api_config()
    client = NewApiClient(
        cfg.base_url,
        basic_auth_username=cfg.basic_auth_username,
        basic_auth_password=cfg.basic_auth_password,
    )
    client._ctx.check_hostname = False
    client._ctx.verify_mode = ssl.CERT_NONE
    client.connect(cfg.admin_username, cfg.admin_password)
    return client


def configure() -> None:
    client = admin_client()
    channels = client.list_channels()
    for region, pool in POOLS.items():
        key = os.environ.get(pool["key_env"], "")
        if not key:
            raise RuntimeError(f"missing {pool['key_env']}")
        models = [item[0] for item in pool["models"].values()]
        mapping = {item[0]: item[1] for item in pool["models"].values()}
        existing = next((item for item in channels if item.get("name") == pool["name"]), None)
        payload = {
            "name": pool["name"],
            "type": 54,
            "key": key,
            "base_url": pool["base_url"],
            "models": ",".join(models),
            "group": region,
            "model_mapping": json.dumps(mapping),
            "status": 1,
        }
        if existing:
            payload["id"] = int(existing["id"])
            client.update_channel(payload)
        else:
            client.add_channel(payload)
        print("configured", pool["name"], "group", region, "models", payload["models"], flush=True)
    options = client.get_options()
    option = next((item for item in options if item.get("key") == "ModelPrice"), None)
    prices = json.loads((option or {}).get("value") or "{}")
    for pool in POOLS.values():
        for public_model, _ in pool["models"].values():
            prices[public_model] = 0.25
    client.put_option("ModelPrice", json.dumps(prices, ensure_ascii=False))
    for option_key in ("GroupRatio", "group_ratio_setting.group_ratio", "TopupGroupRatio"):
        current = next((item for item in options if item.get("key") == option_key), None)
        ratios = json.loads((current or {}).get("value") or "{}")
        for region in POOLS:
            ratios[region] = 1
        client.put_option(option_key, json.dumps(ratios, ensure_ascii=False))
    usable_option = next((item for item in options if item.get("key") == "UserUsableGroups"), None)
    usable = json.loads((usable_option or {}).get("value") or "{}")
    for region in POOLS:
        usable[region] = f"Seedance {region} test pool"
    client.put_option("UserUsableGroups", json.dumps(usable, ensure_ascii=False))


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
        with urllib.request.urlopen(req, timeout=timeout, context=LOCAL_TLS) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"raw": raw[:1200]}
        return exc.code, data


def run_task(token: str, region: str, label: str, model: str, endpoint: str, prompt: str):
    started = time.time()
    code, body = request(
        "POST",
        "/v1/video/generations",
        token,
        {"model": model, "prompt": prompt, "seconds": "5", "size": "480p"},
    )
    result = {
        "region": region,
        "label": label,
        "model": model,
        "endpoint": endpoint,
        "submit_http": code,
        "submit": body,
        "status": "SUBMIT_FAILED",
        "seconds": 0,
    }
    task_id = str(body.get("id") or body.get("task_id") or "")
    if code != 200 or not task_id:
        result["seconds"] = round(time.time() - started, 1)
        print("submit_failed", region, label, code, json.dumps(body, ensure_ascii=False)[:500], flush=True)
        return result
    result["task_id"] = task_id
    print("submitted", region, label, task_id, flush=True)
    deadline = started + 900
    final = {}
    while time.time() < deadline:
        code, final = request("GET", f"/v1/video/generations/{task_id}", token, timeout=60)
        task = final.get("data") if isinstance(final.get("data"), dict) else final
        status = str(task.get("status", ""))
        if status.lower() in {"completed", "succeeded", "success", "failed", "failure", "expired", "cancelled"}:
            break
        time.sleep(5)
    result["status"] = str(task.get("status") or "TIMEOUT")
    result["task_quota"] = task.get("quota")
    result["fail_reason"] = task.get("fail_reason") or final.get("message") or ""
    result["video_url"] = str(
        task.get("result_url") or (task.get("content") or {}).get("video_url") or task.get("url") or ""
    )
    result["seconds"] = round(time.time() - started, 1)
    if result["status"].upper() in {"SUCCESS", "SUCCEEDED", "COMPLETED"} and result["video_url"]:
        try:
            EVIDENCE.mkdir(parents=True, exist_ok=True)
            target = EVIDENCE / f"{region}-{label}.mp4"
            with urllib.request.urlopen(result["video_url"], timeout=90, context=LOCAL_TLS) as response:
                target.write_bytes(response.read())
            result["video_file"] = str(target)
        except Exception as exc:  # noqa: BLE001
            result["download_error"] = str(exc)
    print("finished", region, label, result["status"], result["seconds"], flush=True)
    return result


def create_group_token(region: str) -> str:
    # Reuse the local test user/token created during setup to avoid repeatedly
    # hitting the development login rate limit. IDs 4 and 8 are test-only rows.
    import subprocess
    subprocess.run([
        "docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "new_api",
        "-c", f'update users set "group"=\'{region}\', quota=100000000 where id=4; update tokens set "group"=\'{region}\' where id=8;',
    ], check=True, capture_output=True, text=True)
    result = subprocess.run([
        "docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "new_api",
        "-Atc", "select key from tokens where id=8;",
    ], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def test(region: str, only_model: str, prompt: str) -> None:
    jobs = []
    for region_name in (POOLS if region == "both" else [region]):
        pool = POOLS[region_name]
        token = create_group_token(region_name)
        for label, (model, endpoint) in pool["models"].items():
            if only_model and model != only_model:
                continue
            jobs.append((token, region_name, label, model, endpoint))
    if not jobs:
        raise RuntimeError("no matching models")
    results = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
        futures = [executor.submit(run_task, *job, prompt) for job in jobs]
        for future in futures:
            results.append(future.result())
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = EVIDENCE / f"report-{int(time.time())}.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    success = sum(1 for item in results if item.get("video_file"))
    summary = {"total": len(results), "success": success, "success_rate": f"{success / len(results) * 100:.1f}%", "report": str(report)}
    print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)
    if success == 0:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["configure", "test"])
    parser.add_argument("--region", choices=["cn", "en", "cn-flash", "en-flash", "both"], default="both")
    parser.add_argument("--model", default="")
    parser.add_argument("--prompt", default="A small red cube rotating on a white background, clean studio lighting.")
    args = parser.parse_args()
    if args.action == "configure":
        configure()
    else:
        test(args.region, args.model, args.prompt)


if __name__ == "__main__":
    main()
