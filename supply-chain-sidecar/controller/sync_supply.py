"""Compile the trusted purchase manifest and quote sheet into a LiteLLM config."""
import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
import uuid

import httpx
import yaml

from .schemas import load_rows
from .render import render

MOCK = 'http://mock-upstream:8000/v1'
MOCK_PREFIXES = ['claude-of-', 'cl-cc1-', 'cl-cc-']
TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}\Z')


def strings(value):
    if not isinstance(value, list) or not all(type(x) is str and x for x in value):
        raise ValueError('expected string list')
    return set(value)


def endpoint(base, allowlist):
    if base not in allowlist or not re.fullmatch(r'https?://[a-zA-Z0-9.-]+(?::[0-9]+)?(?:/[a-zA-Z0-9_-]+)*/v1(?:beta)?', base):
        raise ValueError('unauthorized endpoint')
    if base != MOCK and urlsplit(base).scheme != 'https':
        raise ValueError('HTTPS required')
    return base


def discover(base, env, fmt):
    """Read a model list only. Never follow next-page URLs, redirects or env proxies."""
    key = os.environ[env]
    if not key:
        raise ValueError('missing upstream credential')
    protocols = ['gemini'] if base.endswith('/v1beta') else ['openai', 'anthropic', 'gemini']
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        for protocol in (protocols if fmt == 'auto' else [fmt]):
            headers = {'openai': {'Authorization': 'Bearer ' + key},
                       'anthropic': {'x-api-key': key, 'anthropic-version': '2023-06-01'},
                       'gemini': {'x-goog-api-key': key}}[protocol]
            with client.stream('GET', base + '/models', headers=headers) as response:
                if fmt == 'auto' and protocol != protocols[-1] and response.status_code in (401, 403, 404):
                    continue
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw) > 2**20:
                        raise ValueError('model list too large')
                body = json.loads(raw)
                if protocol == 'gemini' or (fmt == 'auto' and 'models' in body):
                    return 'gemini', {m['name'].removeprefix('models/') for m in body['models']
                                      if 'generateContent' in m.get('supportedGenerationMethods', [])}
                data = body['data']
                if fmt == 'auto' and data and all(m.get('type') == 'model' for m in data):
                    protocol = 'anthropic'
                return protocol, {m['id'] for m in data}


FORMATS = ('openai', 'anthropic', 'gemini')
SPEC_FIELDS = set('api_base api_key_env api_format fallback_format mode key_mode brand brands purpose prefixes enabled_groups group_keys models models_override discover_models default_tpm'.split())


class ManifestLoader(yaml.SafeLoader):
    """Reject repeated keys instead of silently discarding supplier definitions."""
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError('duplicate manifest key')
        return mapping


def key_ref(value, *, explicit=False):
    if isinstance(value, dict) and set(value) in ({'env'}, {'api_key_env'}):
        value = next(iter(value.values()))
    elif isinstance(value, str) and value.startswith('os.environ/'):
        value = value[len('os.environ/'):]
    elif isinstance(value, str) and value.startswith('${') and value.endswith('}'):
        value = value[2:-1]
    elif explicit:
        raise ValueError('api_key requires an explicit environment reference')
    if not isinstance(value, str) or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', value):
        raise ValueError('expected environment variable name, not a credential')
    return value


def supplier_specs(entries):
    if not isinstance(entries, (dict, list)):
        raise ValueError('expected supplier mapping or list')
    pairs = entries.items() if isinstance(entries, dict) else ((None, item) for item in entries)
    seen = set()
    for label, raw in pairs:
        if not isinstance(raw, dict):
            raise ValueError('invalid supplier entry')
        spec = raw.copy()
        name = spec.pop('name', label)
        if not isinstance(name, str) or not name.strip() or name != name.strip() or name in seen:
            raise ValueError('missing, invalid or duplicate supplier name')
        if isinstance(entries, dict) and name != label:
            raise ValueError('conflicting supplier name')
        seen.add(name)
        for alias, canonical in [('base_url', 'api_base'), ('auth_mode', 'key_mode'),
                                 ('mode', 'key_mode'), ('api_key', 'api_key_env')]:
            if alias in spec:
                if canonical in spec:
                    raise ValueError('conflicting supplier aliases')
                value = spec.pop(alias)
                spec[canonical] = key_ref(value, explicit=True) if alias == 'api_key' else value
        if 'api_key_env' in spec:
            spec['api_key_env'] = key_ref(spec['api_key_env'])
        if 'group_keys' in spec:
            if not isinstance(spec['group_keys'], dict):
                raise ValueError('expected group key mapping')
            spec['group_keys'] = {group: key_ref(ref) for group, ref in spec['group_keys'].items()}
        yield name, spec


def model_list(values):
    result = strings(values)
    if not all(TOKEN.fullmatch(m) and not m.lower().startswith(('sk-', 'aiza')) for m in result):
        raise ValueError('invalid model or group name')
    return result


def resolve(spec, prefix, env, cache):
    fmt = spec.get('api_format', 'auto')
    fallback = spec.get('fallback_format', fmt)
    if fmt not in (*FORMATS, 'auto') or fallback not in (*FORMATS, 'auto'):
        raise ValueError('invalid protocol')
    overrides = spec.get('models_override', [])
    override = model_list(overrides.get(prefix, []) if isinstance(overrides, dict) else overrides)
    allowed = model_list(spec.get('models', []))
    if allowed and override - allowed:
        raise ValueError('override exceeds model allowlist')
    dynamic = spec.get('discover_models', fmt == 'auto' or not allowed)
    if type(dynamic) is not bool or (not dynamic and fmt == 'auto'):
        raise ValueError('invalid discovery settings')
    if not dynamic:
        return fmt, override or allowed
    cache_key = (spec['api_base'], env, fmt)
    if cache_key not in cache:
        try:
            cache[cache_key] = discover(*cache_key)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404, 405, 429, 500, 502, 503, 504):
                raise
            cache[cache_key] = None
        except httpx.TransportError:
            cache[cache_key] = None
    result = cache[cache_key]
    if result is None:
        if not override or fallback not in FORMATS:
            raise ValueError('discovery unavailable without explicit fallback')
        return fallback, override
    protocol, offered = result
    authorized = override or allowed
    if authorized:
        actual = {m for m in authorized if m in offered or prefix + m in offered}
        return protocol, actual or override
    # With no local catalog, only recognized brand families and chat models pass below.
    key = os.environ.get(env)
    grouped = spec.get('key_mode', spec.get('mode', 'single_key_prefix')) == 'single_key_prefix'
    others = tuple(set(spec.get('enabled_groups', spec.get('prefixes', []))) - {prefix})
    names = {m.removeprefix(prefix) if grouped else m for m in offered if isinstance(m, str) and
             TOKEN.fullmatch(m) and not m.startswith(others) and not (key and key in m)}
    return protocol, names


CHAT_FAMILIES = {'anthropic': 'claude', 'google': 'gemini', 'openai': 'gpt|o[134]',
                 'gpt': 'gpt|o[134]', 'alibaba': 'qwen|qwq', '智谱': 'glm',
                 '火山': 'doubao', '豆包': 'doubao', 'meta': 'llama', 'xai': 'grok'}


def matches_model(model, brands):
    name = model.lower()
    if re.search(r'image|imagen|banana|video|audio|tts|embed|rerank|speech|whisper|veo|sora|robotics', name):
        return False
    return any(re.match(r'^(?:' + CHAT_FAMILIES.get(b, re.escape(b)) + r')(?:[-.:_0-9]|$)', name)
               for b in brands)


def inventory(rows, manifest, skipped=None):
    skipped = [] if skipped is None else skipped
    nodes, specs, cache = [], {}, {}
    for supplier, spec in supplier_specs(manifest['suppliers']):
        if set(spec) - SPEC_FIELDS:
            raise ValueError('unknown supplier setting')
        base = spec['api_base']
        mock = supplier == 'mock' and base == MOCK
        endpoint(base, strings(manifest.get('allowlist', [MOCK] if mock else [])))
        groups = model_list(spec.get('enabled_groups', spec.get('prefixes', MOCK_PREFIXES if mock else [])))
        if 'prefixes' in spec:
            groups &= model_list(spec['prefixes'])
        mode = spec.get('key_mode', spec.get('mode', 'single_key_prefix'))
        if mode not in ('single_key_prefix', 'per_group_key') or spec.get('purpose', 'chat') != 'chat':
            raise ValueError('invalid mode or purpose')
        refs = ({g: key_ref(spec['api_key_env']) for g in groups} if mode == 'single_key_prefix'
                else {g: key_ref(v) for g, v in spec['group_keys'].items() if g in groups})
        brands = strings(spec.get('brands', [spec.get('brand', 'Claude' if mock else '')]))
        specs[supplier] = spec, mode, groups, refs, {b.casefold() for b in brands}
    for row in rows:
        number = row['row_number']
        entry = specs.get(row['supplier'])
        reason = None
        if row['tier'] is None: reason = row['skip_reason']
        elif row['purpose'] != 'chat': reason = 'non_chat'
        elif not entry: reason = 'supplier_not_configured'
        elif not entry[4].intersection(row['brands']): reason = 'brand_mismatch'
        elif not row['prefixes']: reason = 'missing_group'
        if reason:
            skipped.append(dict(row=number, reason=reason)); continue
        spec, mode, groups, refs, _ = entry
        hits = groups.intersection(row['prefixes'])
        reason = 'group_not_enabled' if not hits else 'missing_group_key'
        count = len(nodes)
        for prefix in sorted(hits.intersection(refs)):
            env = refs[prefix]
            fmt, models = resolve(spec, prefix, env, cache)
            reason = 'no_matching_models'
            for model in sorted(models):
                if not matches_model(model, row['brands']):
                    continue
                actual = prefix + model if mode == 'single_key_prefix' else model
                identity = [row['supplier'], spec['api_base'], actual]
                if mode == 'per_group_key': identity += [prefix]
                ident = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(identity, ensure_ascii=True)))
                nodes.append(dict(id=ident, api_base=spec['api_base'], api_format=fmt, api_key_env=env,
                                  upstream_model=actual, tier=row['tier'], model=model, row=number, svip=row['svip'],
                                  tpm_wan=row['tpm_wan'], tpm=row['tpm'] if row['tpm'] is not None else spec.get('default_tpm', 10000)))
        if len(nodes) == count: skipped.append(dict(row=number, reason=reason))
    if len({n['id'] for n in nodes}) != len(nodes) or any(type(n['tpm']) is not int or n['tpm'] < 1 for n in nodes):
        raise ValueError('ambiguous deployment or invalid TPM')
    return sorted(nodes, key=lambda n: n['id'])


def atomic(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == data:
        if path.stat().st_mode & 0o777 != mode:
            path.chmod(mode)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            tmp.chmod(mode)
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def writer_lock(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'sync.lock').open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def safe_ids(config):
    # Never interpolate old config values (even purported model IDs) into stdout.
    return {str(uuid.UUID(n['model_info']['id'])): n for n in config.get('model_list', [])}


def sync(workbook, suppliers, config, state, dry_run=False):
    with nullcontext() if dry_run else writer_lock(state):
        rows = load_rows(workbook)
        manifest = yaml.load(suppliers.read_text(encoding='utf-8'), Loader=ManifestLoader)
        skipped = []
        nodes = inventory(rows, manifest, skipped)
        qfile = state / 'quarantine.json'
        q = json.loads(qfile.read_bytes()) if qfile.exists() else {}
        if not isinstance(q, dict) or not all(isinstance(v, str) for v in q.values()):
            raise ValueError('invalid quarantine')
        active = [n for n in nodes if n['id'] not in q]
        new = render(active, allow_lab_fallback=manifest.get('allow_lab_fallback', False))
        previous = config.read_bytes() if config.exists() else b''
        old = yaml.safe_load(previous) or {}
        before, after = safe_ids(old), safe_ids(new)
        payload = yaml.safe_dump(new, sort_keys=False, allow_unicode=True).encode()
        preview = {tier: sorted({n['row'] for n in active if n['tier'] == tier})
                   for tier in ('premium', 'standard', 'economy')}
        for number in sorted({n['row'] for n in nodes} - {n['row'] for n in active}):
            skipped.append(dict(row=number, reason='quarantined'))
        summary = dict(rows=len(rows), inventory=len(nodes), active=len(after),
                       skipped=sorted(skipped, key=lambda r: r['row']), tier_preview=preview,
                       catalog_tiers={tier: [r['row_number'] for r in rows if r['tier'] == tier] for tier in preview},
                       empty_inventory_guard=not nodes,
                       added=sorted(after.keys()-before.keys()), removed=sorted(before.keys()-after.keys()),
                       changed=sorted(i for i in before.keys() & after.keys() if before[i] != after[i]),
                       aliases=sorted({n['model_name'] for n in after.values()}),
                       config_changed=old != new)
        if not dry_run:
            if not nodes:
                raise ValueError('refusing empty procurement inventory')
            # Config is committed last. A failed discovery never opens any output file.
            lkg = state / 'last-known-good.yaml'
            if previous and old != new:
                atomic(lkg, previous)
            elif not lkg.exists():
                atomic(lkg, payload)
            atomic(state / 'inventory.json', json.dumps(nodes, sort_keys=True).encode())
            atomic(config, payload, mode=0o644)
        return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    defaults = dict(WORKBOOK='1205报价表.xlsx', SUPPLIERS='configs/suppliers.yaml', CONFIG='litellm/config.yaml', STATE='state')
    try:
        paths = [Path(os.environ.get('SUPPLY_' + k, '/supply/' + v)) for k, v in defaults.items()]
        print(json.dumps(sync(*paths, dry_run=args.dry_run), sort_keys=True))
    except Exception as exc:
        print('supply sync failed: ' + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
