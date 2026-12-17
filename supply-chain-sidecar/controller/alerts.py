"""Set SUPPLY_WEBHOOK_URL and optional SUPPLY_WEBHOOK_KIND=generic|telegram|feishu.
Telegram expects the full sendMessage URL and SUPPLY_TELEGRAM_CHAT_ID. No probe bodies.
Delivery is transition-deduplicated by the durable quarantine outbox (at least once).
SUPPLY_REDIS_PASSWORD is used by the scheduler lock, never included in alerts.
"""
import os
from urllib.parse import urlsplit

import httpx


def notify(node, reason):
    url = os.getenv('SUPPLY_WEBHOOK_URL')
    if not url:
        return True
    host = urlsplit(url).hostname
    kind = os.getenv('SUPPLY_WEBHOOK_KIND') or ({'api.telegram.org': 'telegram',
            'open.feishu.cn': 'feishu', 'open.larksuite.com': 'feishu'}.get(host, 'generic'))
    text = f'quarantine {node} {reason}'
    if kind == 'telegram':
        payload = {'chat_id': os.getenv('SUPPLY_TELEGRAM_CHAT_ID'), 'text': text}
    elif kind == 'feishu':
        payload = {'msg_type': 'text', 'content': {'text': text}}
    elif kind == 'generic':
        payload = {'event': 'quarantine', 'id': node, 'reason': reason}
    else:
        return False
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            r = client.post(url, json=payload)
        if not r.is_success:
            return False
        if kind == 'telegram':
            return r.json().get('ok') is True
        if kind == 'feishu':
            data = r.json()
            return data.get('code', data.get('StatusCode')) == 0
        return True
    except (httpx.HTTPError, ValueError, AttributeError):
        return False
