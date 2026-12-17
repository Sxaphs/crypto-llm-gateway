# -*- coding: utf-8 -*-
"""Configure the existing Doubao channel for hiflow without printing secrets."""
from __future__ import annotations

import json
import os
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.config import load_new_api_config
from lib.newapi import NewApiClient

PUBLIC_MODEL = "doubao-seedance-2-0-260128"
UPSTREAM_MODEL = "dreamina-seedance-2-0-260128"
PRICE = os.environ.get("HIFLOW_SELL_PRICE", "0.25")
KEY = os.environ.get("HIFLOW_KEY", "")
if not KEY:
    raise RuntimeError("HIFLOW_KEY is required")

cfg = load_new_api_config()
client = NewApiClient(
    cfg.base_url,
    basic_auth_username=cfg.basic_auth_username,
    basic_auth_password=cfg.basic_auth_password,
)
# Local Caddy uses a private development CA. Never use this bypass in production.
client._ctx.check_hostname = False
client._ctx.verify_mode = ssl.CERT_NONE
client.connect(cfg.admin_username, cfg.admin_password)

channels = client.list_channels()
matched = next((item for item in channels if int(item.get("type", 0)) == 54), None)
models = set((matched or {}).get("models", "").split(","))
models.discard("")
models.add(PUBLIC_MODEL)
payload = {
    "name": (matched or {}).get("name") or "doubao-video",
    "type": 54,
    "key": KEY,
    "base_url": "https://video.example.invalid",
    "models": ",".join(sorted(models)),
    "group": "default",
    "model_mapping": json.dumps({PUBLIC_MODEL: UPSTREAM_MODEL}),
    "setting": (matched or {}).get("setting") or "",
    "settings": (matched or {}).get("settings") or "",
}
if matched:
    payload["id"] = int(matched["id"])
    client.update_channel(payload)
    channel_id = payload["id"]
else:
    client.add_channel(payload)
    channel_id = next(
        int(item["id"])
        for item in client.list_channels()
        if int(item.get("type", 0)) == 54 and item.get("name") == payload["name"]
    )

options = client.get_options()
price_option = next((item for item in options if item.get("key") == "ModelPrice"), None)
prices = json.loads((price_option or {}).get("value") or "{}")
prices[PUBLIC_MODEL] = float(PRICE)
client.put_option("ModelPrice", json.dumps(prices, ensure_ascii=False))
print(json.dumps({
    "channel_id": channel_id,
    "type": 54,
    "base_url": payload["base_url"],
    "public_model": PUBLIC_MODEL,
    "upstream_model": UPSTREAM_MODEL,
    "model_price": prices[PUBLIC_MODEL],
    "models": payload["models"],
}, ensure_ascii=False, indent=2))
