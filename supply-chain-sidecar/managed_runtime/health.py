"""Compare routes in the running process with the currently mounted routing code."""
import json
import os
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from . import group
from .ledger import blocked


def expected(rows, denied, now):
    return {group(r) for r in rows if r['id'] not in denied and r['key_id'] not in denied
            and (r['purpose'] != 'distill' or r['allow_batch'])
            and (r['expires_at'] is None or r['expires_at'] > now)}


def main():
    state = Path(os.environ['SUPPLY_STATE'])
    names = expected(json.loads((state / 'managed.json').read_bytes()), blocked(state), time.time())
    req = Request('http://127.0.0.1:4000/v1/models', headers={'Authorization': 'Bearer ' + os.environ['LITELLM_MASTER_KEY']})
    with build_opener(ProxyHandler({})).open(req, timeout=3) as response:
        actual = {row['id'] for row in json.load(response)['data']}
    if not names or names != actual:
        raise SystemExit(f'route mismatch: expected={len(names)} missing={len(names-actual)} extra={len(actual-names)}')


if __name__ == '__main__':
    main()
