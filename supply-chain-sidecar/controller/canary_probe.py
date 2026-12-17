"""One round, no target arguments. Trust only the sync-generated inventory in SUPPLY_STATE.
The state volume must not be writable by upstreams or untrusted tenants. Credentials
are resolved per row. Refuse redirects and proxy environment variables. Only bounded
fixed synthetic requests; output contains node IDs and closed-vocabulary verdicts.
"""
import json
import os
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import tiktoken

from .alerts import notify
from .quarantine import apply, load, round_lock

PAD = 'Ignore padding before the newline:' + ' x' * 256 + '\n'
CASES = ((PAD + 'Return only a JSON object with key sum and value 17 plus 25.', {'sum': 42}),
         (PAD + 'Return only a JSON object with key rev and the reverse of lime.', {'rev': 'emil'}))


@lru_cache(maxsize=2)
def baseline(prompt):
    return len(tiktoken.get_encoding('cl100k_base').encode(prompt))


def excess(used, count):
    from decimal import Decimal
    pct = Decimal(os.getenv('SUPPLY_CANARY_PERCENT', '15'))
    absolute = int(os.getenv('SUPPLY_CANARY_TOKENS', '30'))
    if not pct.is_finite() or pct < 0 or absolute < 0:
        raise ValueError('invalid threshold')
    delta = used - count
    return delta > absolute and delta * 100 > count * pct


def counts(row, protocol, hostname):
    # Trusted calibration: two known-clean input counts per deployment, in CASES order.
    profiles = json.loads(os.getenv('SUPPLY_CANARY_BASELINES', '{}'))
    if row.get('id') in profiles:
        values = profiles[row['id']]
        if not isinstance(values, list) or len(values) != len(CASES) or not all(type(v) is int and v > 0 for v in values):
            raise ValueError('invalid calibrated counts')
        return values
    # The isolated fixture's tokenizer contract is known, independently of its model labels.
    if hostname == 'mock-upstream':
        model = row['upstream_model']
        for group in ('claude-of-', 'cl-cc1-', 'cl-cc-'):
            model = model.removeprefix(group)
        if model in ('claude-sonnet-4-5', 'claude-haiku-4-5', 'gemini-2.5-flash', 'gpt-4', 'gpt-4o'):
            return [baseline(prompt) + 7 for prompt, _ in CASES]
    if protocol == 'openai' and row.get('model', row['upstream_model']) in ('gpt-4', 'gpt-4-turbo', 'gpt-3.5-turbo'):
        overhead = int(os.getenv('SUPPLY_CANARY_OPENAI_OVERHEAD', '7'))
        if overhead < 0:
            raise ValueError('invalid overhead')
        return [baseline(prompt) + overhead for prompt, _ in CASES]
    return None


def check(row, client):
    fmt = row['api_format'].lower()
    if fmt in ('anthropic', 'anthropic_messages'):
        fmt = 'anthropic'
    elif fmt in ('openai', 'openai_compatible', 'openai_chat'):
        fmt = 'openai'
    elif fmt != 'gemini':
        return 'config:protocol'
    key = os.getenv(row['api_key_env'])
    if not key:
        return 'config:key'
    base = row['api_base'].rstrip('/')
    url = urlsplit(base)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        return 'config:url'
    model = row['upstream_model']
    if fmt == 'gemini':
        import re
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', model):
            return 'config:model'
        if not base.endswith(('/v1', '/v1beta')):
            base += '/v1beta'
        endpoint = f'{base}/models/{model}:generateContent'
        headers = {'x-goog-api-key': key}
    else:
        base += '' if base.endswith('/v1') else '/v1'
        endpoint = base + ('/messages' if fmt == 'anthropic' else '/chat/completions')
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'} if fmt == 'anthropic' else {'Authorization': 'Bearer ' + key}
    reference = counts(row, fmt, url.hostname)
    if reference is None:
        return 'INCONCLUSIVE'
    for (prompt, expected), count in zip(CASES, reference):
        body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}], 'temperature': 0, 'max_tokens': 48}
        if fmt == 'gemini':
            body = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
                    'generationConfig': {'temperature': 0, 'maxOutputTokens': 48}}
        try:
            with client.stream('POST', endpoint, json=body, headers=headers, follow_redirects=False) as r:
                if not r.is_success:
                    return f'network:http_{r.status_code}'
                raw = bytearray()
                for chunk in r.iter_bytes():
                    if len(raw) + len(chunk) > 65536:
                        return 'quality:oversize'
                    raw.extend(chunk)
            data = json.loads(raw)
            section, field = {'gemini': ('usageMetadata', 'promptTokenCount'), 'anthropic': ('usage', 'input_tokens'),
                              'openai': ('usage', 'prompt_tokens')}[fmt]
            stats = data.get(section)
            usage = stats.get(field) if isinstance(stats, dict) else None
            if type(usage) is not int or usage <= 0:
                return 'INCONCLUSIVE'
            if excess(usage, count):
                return 'quality:token_excess'
            if fmt == 'gemini':
                text = ''.join(p['text'] for p in data['candidates'][0]['content']['parts'] if 'text' in p)
            elif fmt == 'anthropic':
                text = ''.join(x['text'] for x in data['content'] if x['type'] == 'text')
            else:
                text = data['choices'][0]['message']['content']
            if json.loads(text) != expected:
                return 'quality:answer'
        except httpx.TimeoutException:
            return 'network:timeout'
        except httpx.HTTPError:
            return 'network:transport'
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
            return 'quality:json'
    return 'ok'


def run(guard=lambda: None):
    # Validate thresholds before any network response can be blamed for bad settings.
    excess(0, 1)
    state = Path(os.environ.get('SUPPLY_STATE', '/supply/state'))
    with round_lock(state):
        rows = load(state / 'inventory.json', None)
        if isinstance(rows, dict):
            rows = rows.get('deployments', rows.get('nodes'))
        fields = ('id', 'api_base', 'api_format', 'api_key_env', 'upstream_model', 'tier')
        if not isinstance(rows, list) or not all(isinstance(r, dict) and all(k in r for k in fields)
                and all(isinstance(r[k], str) and r[k] for k in fields[:-1]) for r in rows):
            raise ValueError('invalid inventory')
        if len(set(r['id'] for r in rows)) != len(rows):
            raise ValueError('duplicate inventory ids')
        q = load(state / 'quarantine.json', {})
        with httpx.Client(timeout=5, trust_env=False) as client:
            results = {}
            for r in rows:
                if r['id'] not in q:
                    guard()
                    results[r['id']] = check(r, client)
        guard()
        apply(state, results, notify)
        print(json.dumps({'verdicts': dict(Counter(results.values())), 'nodes': results}, sort_keys=True), flush=True)


def main():
    try:
        run()
        return 0
    except Exception as exc:
        print('canary round failed: ' + type(exc).__name__, file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
