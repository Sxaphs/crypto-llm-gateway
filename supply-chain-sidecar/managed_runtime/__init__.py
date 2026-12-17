"""Managed inventory -> private, single-deployment LiteLLM routes."""
import base64
import hashlib
import json
import math
import re
from urllib.parse import urlsplit


VENDOR_POOLS = {'Provider A': 'coding-alpha', 'Provider B': 'coding-beta',
                'Provider C': 'distill-gamma', 'Provider D': 'coding-delta'}


def group(row):
    purpose, tier = row['purpose'], row['tier']
    if row.get('resource'):
        pool = VENDOR_POOLS.get(row['resource'])
        if not pool or pool.split('-')[0] != purpose or tier == 'lab':
            raise ValueError('Resource purpose mismatch')
        return pool + '/' + row['model']
    if purpose == 'lab' and tier in ('lab', 'vip', 'official'):
        return 'lab/' + row['model']
    if purpose in ('coding', 'distill') and tier in ('vip', 'official'):
        return f"{purpose}-{tier}/{row['model']}"
    raise ValueError('invalid pool')


def private(row):
    return 'managed-' + hashlib.sha256(row['id'].encode()).hexdigest()


def inventory(raw):
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError('expected list')
    ids, names, keys = set(), set(), {}
    for r in rows:
        for k in ('id', 'key_id', 'model', 'upstream_model', 'encrypted_key'):
            if not isinstance(r[k], str) or not r[k].strip() or r[k].strip() != r[k]:
                raise ValueError('invalid field')
        group(r)
        env = r['api_key_env']
        if not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', env) or env in names or r['id'] in ids:
            raise ValueError('invalid or duplicate identifier')
        names.add(env)
        ids.add(r['id'])
        origin = urlsplit(r['api_base'])
        if not (origin.hostname and origin.scheme == 'https' and origin.username is None
                and r['api_base'].rstrip('/') == 'https://' + origin.netloc
                and origin.path in ('', '/') and not re.search(r'[\\\s]', origin.netloc)
                and origin.port != 0):
            raise ValueError('expected HTTPS origin')
        fmt = r['api_format']
        if fmt not in ('anthropic', 'openai', 'gemini'):
            raise ValueError('unknown provider')
        for name in (r['model'], r['upstream_model']):
            if not re.fullmatch(r'[\w.:-]+(?:/[\w.:-]+)*', name):
                raise ValueError('invalid model')
            if 'fable52' in re.sub('[^a-z0-9]', '', name.lower()) and fmt != 'anthropic':
                raise ValueError('native anthropic required')
        for k in ('max_parallel', 'rpm', 'tpm'):
            if type(r[k]) is not int or r[k] < 0:
                raise ValueError('invalid quota')
        from .meter import validate
        validate(r)
        for k in ('expires_at', 'balance', 'daily_budget'):
            v = r[k]
            if v is None:
                continue
            if type(v) not in (float, int) or not math.isfinite(v) or v < 0:
                raise ValueError('invalid amount')
        if not all(type(r[k]) is bool for k in ('allow_probe', 'allow_batch')):
            raise ValueError('invalid flags')
        limits = tuple(r[k] for k in ('max_parallel', 'rpm', 'tpm', 'daily_budget', 'balance'))
        if keys.setdefault(r['key_id'], limits) != limits:
            raise ValueError('inconsistent shared key limits')
    return rows


def render(rows, master):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not re.fullmatch('[0-9A-Fa-f]{64}', master):
        raise ValueError('invalid encryption key')
    aes = AESGCM(bytes.fromhex(master))
    models, secrets = [], {}
    for r in rows:
        blob = base64.b64decode(r['encrypted_key'], validate=True)
        secret = aes.decrypt(blob[:12], blob[12:], None).decode()
        if not secret or any(c in secret for c in '\x00\r\n'):
            raise ValueError('invalid key')
        # Namespace publisher names so they cannot shadow process settings.
        env = 'MANAGED_NODE_' + r['api_key_env']
        secrets[env] = secret
        official = r['tier'] == 'official'
        base = r['api_base'].rstrip('/') + ('/v1' if r['api_format'] == 'openai' else '')
        models.append({'model_name': private(r), 'model_info': {'id': r['id']},
                       'litellm_params': {'model': r['api_format'] + '/' + r['upstream_model'],
                                          'api_base': base, 'api_key': 'os.environ/' + env,
                                          'stream_timeout': 15 if official else 5,
                                          'timeout': 90 if official else 30, 'max_retries': 0}})
    # Only the front end can retry: each attempt needs its own quota reservation.
    return {'model_list': models,
            'router_settings': {'fallbacks': [], 'num_retries': 0, 'allowed_fails': 3,
                                'cooldown_time': 120},
            'litellm_settings': {'redact_user_api_key_info': True, 'set_verbose': False,
                                 'turn_off_message_logging': True, 'cache': False,
                                 'success_callback': [], 'failure_callback': []},
            'general_settings': {'master_key': 'os.environ/LITELLM_MASTER_KEY',
                                 'disable_spend_logs': True}}, secrets
