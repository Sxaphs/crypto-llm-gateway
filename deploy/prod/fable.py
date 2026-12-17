"""Single Anthropic deployment. Run from /supply with the sidecar controller on sys.path."""
import json
import os
import re
import sys
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from controller.quarantine import load, round_lock
from controller.render import render

ROOT = Path('/supply')
MODEL = 'claude-fable-5-2'
# Keep quarantine and calibration across key and origin rotation.
NODE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'tier-vip/anthropic/' + MODEL))


def origin(value):
    if not re.fullmatch(r'https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?', value):
        raise ValueError('expected HTTPS origin')
    url = urlsplit(value)
    if url.port == 0 or not url.hostname or len(url.hostname) > 253:
        raise ValueError('invalid authority')
    if ':' not in url.hostname:
        for label in url.hostname.split('.'):
            if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label):
                raise ValueError('invalid host')
    return value


def atomic(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open('wb') as out:
            out.write(data)
            out.flush()
            tmp.chmod(mode)
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def sync(root, env, *, round_locked=False):
    base = origin(env.get('FABLE_API_BASE', ''))
    if not env.get('FABLE_API_KEY', '').strip():
        raise ValueError('missing FABLE_API_KEY')
    row = dict(id=NODE, tier='standard', model=MODEL, upstream_model=MODEL,
               api_format='anthropic', api_base=base, api_key_env='FABLE_API_KEY', tpm=10000)
    state = root / 'state'
    state.mkdir(parents=True, exist_ok=True)
    # canary and release already hold this lock while running controller.sync_supply.
    with nullcontext() if round_locked else round_lock(state):
        blocked = load(state / 'quarantine.json', {})
        if not isinstance(blocked, dict) or not all(isinstance(v, str) for v in blocked.values()):
            raise ValueError('invalid quarantine')
        # Probes need the literal origin; the proxy resolves its own environment.
        config = render([] if NODE in blocked else [dict(row, api_base='os.environ/FABLE_API_BASE')])
        payload = yaml.safe_dump(config, sort_keys=False).encode()
        atomic(state / 'inventory.json', json.dumps([row], sort_keys=True).encode(), 0o600)
        atomic(root / 'litellm' / 'config.yaml', payload, 0o644)


def main(*, round_locked=False):
    try:
        sync(ROOT, os.environ, round_locked=round_locked)
    except Exception as exc:
        print('Fable sync failed: ' + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
