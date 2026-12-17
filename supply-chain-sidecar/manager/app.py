"""Management API; publication is the only boundary with the runtime."""
from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import SecretStr, ValidationError

from controller.quarantine import load, round_lock, store
from . import upstream
from .accounting import Usage, limits, read_usage
from .db import transaction
from .domain import (Credential, Input, Key, Model, Supplier, blocked, decrypt, deployments,
                     encrypt, node_id)


@asynccontextmanager
async def lifespan(app):
    try:
        token = os.environ['SUPPLY_ADMIN_TOKEN']
        master = os.environ['SUPPLY_ENCRYPTION_KEY']
        if not re.fullmatch('[!-~]+', token) or not re.fullmatch('[0-9a-fA-F]{64}', master):
            raise ValueError
        app.state.auth = ('Bearer ' + token).encode()
        app.state.cipher = AESGCM(bytes.fromhex(master))
        app.state.url = os.environ['SUPPLY_DATABASE_URL']
        app.state.directory = Path(os.environ.get('SUPPLY_STATE', '/supply/state'))
        with transaction(app.state.url, initialize=True):
            pass
    except Exception:
        raise RuntimeError('Manager configuration or database unavailable') from None
    yield


app = FastAPI(lifespan=lifespan, openapi_url=None)


def error(status, message):
    return JSONResponse({'detail': message}, status_code=status)


@app.middleware('http')
async def protect(request: Request, call_next):
    try:
        if request.url.path != '/' and not hmac.compare_digest(
                request.headers.get('authorization', '').encode(), app.state.auth):
            return JSONResponse({'detail': 'Unauthorized'}, 401, headers={'WWW-Authenticate': 'Bearer'})
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except ValidationError:
        return error(422, 'Invalid input')
    except Exception:
        return error(503, 'Operation unavailable')


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return error(422, 'Invalid input')


@app.get('/')
def index():
    path = Path(__file__).with_name('index.html')
    if not path.is_file():
        raise HTTPException(404, 'UI not installed')
    return FileResponse(path)


def public(key):
    result = {'id': key['id'], **{k: key[k] for k in Key.model_fields if k in key}}
    result.setdefault('price_plans', {})
    if key['expires_at']:
        result['expires_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(key['expires_at']))
    return result


def spent(key, now):
    return key.get('spent', 0) if key.get('day') == now // 86400 else 0


def reason(key, supplier, now):
    result = blocked(key, supplier, now)
    if not result and key['daily_budget'] is not None and spent(key, now) >= key['daily_budget']:
        return 'budget_exhausted'
    return result


def quarantine():
    data = load(app.state.directory / 'quarantine.json', {})
    if not isinstance(data, dict):
        raise ValueError('Invalid quarantine')
    return data


@app.get('/api/overview')
def overview():
    with transaction(app.state.url, readonly=True) as db:
        suppliers = {s['id']: s for s in db.all('supplier')}
        keys = db.all('key')
        audit = db.events()
    now = int(time.time())
    isolated = quarantine()
    ledger, usage = read_usage(app.state.directory, now)
    alerts, monitoring = [], []
    for key in keys:
        ident = key['id']
        status = reason(key, suppliers[key['supplier_id']], now)
        last = key.get('last_probe')
        probes = spent(key, now)
        u = usage.get(ident, Usage())
        balance, budget = limits(key, u, probes)
        codes = []
        if ledger == 'unavailable':
            balance = budget = None
            codes.append('ledger_unavailable')
        if balance == 0:
            codes.append('insufficient_funds')
        elif balance is not None and (balance < (key['daily_budget'] or 0) or float(balance)*5 <= key['balance']):
            codes.append('low_balance')
        if budget == 0:
            codes.append('budget_exhausted')
        elif budget is not None and float(budget)*5 <= key['daily_budget']:
            codes.append('budget_warning')
        if status and status != 'disabled' and status not in codes:
            codes.append(status)
        if last and not last['ok']:
            codes.append('probe_failed')
        if key['expires_at'] and now < key['expires_at'] < now + 86400 * 7:
            codes.append('expires_soon')
        if ident in isolated or any(node_id(ident, m) in isolated for m in key['models']):
            codes.append('quarantined')
        alerts.extend(dict(key_id=ident, code=code) for code in codes)
        monitoring.append(dict(key_id=ident, last_probe=last, probe_cost_today=probes,
            blocked=status or next((c for c in codes if c in ('insufficient_funds', 'budget_exhausted')), None),
            business_cost_today=u.ok_today / 1e9 if ledger == 'ready' else None,
            business_cost_total=u.ok_total / 1e9 if ledger == 'ready' else None,
            runtime_cost_today=u.today / 1e9 if ledger == 'ready' else None,
            runtime_cost_total=u.total / 1e9 if ledger == 'ready' else None,
            remaining_balance=balance, remaining_daily_budget=budget, metrics=u.metrics))
    records = [dict(public(key), metrics=monitor['metrics']) for key, monitor in zip(keys, monitoring)]
    from managed_runtime import group
    import json
    try:
        snapshot = json.loads((app.state.directory / 'managed.json').read_bytes())
        published = sorted({group(row) for row in snapshot})
    except FileNotFoundError:
        published, snapshot = [], []
    formats = {}
    for row in snapshot:
        pool = group(row).split('/', 1)[0]
        fmt = row['api_format']
        if formats.setdefault(pool, fmt) != fmt:
            formats[pool] = 'mixed'
    from .billing import expressions
    return dict(suppliers=list(suppliers.values()), keys=records, audit=audit, published_groups=published, published_formats=formats,
                published_billing=expressions(snapshot),
                alerts=alerts, monitoring=monitoring, ledger_status=ledger)


@app.post('/api/suppliers')
def add_supplier(body: Supplier):
    supplier = dict(id=uuid4().hex, **body.model_dump())
    with transaction(app.state.url) as db:
        db.save('supplier', supplier)
        db.audit('supplier.create', supplier['id'])
    return supplier


@app.patch('/api/suppliers/{ident}')
def edit_supplier(ident: str, body: dict):
    with transaction(app.state.url) as db:
        old = db.get('supplier', ident)
        # An existing credential must never be redirected to another origin.
        if not body or set(body) - {'name', 'enabled'}:
            raise HTTPException(422, 'Only name and enabled are mutable')
        supplier = Supplier.model_validate({**{k: old[k] for k in Supplier.model_fields}, **body})
        record = dict(id=ident, **supplier.model_dump())
        db.save('supplier', record)
        db.audit('supplier.update', ident)
    return record


class DraftDiscovery(Input):
    supplier_id: str
    api_key: SecretStr


@app.post('/api/discover')
def discover_draft(body: DraftDiscovery):
    # Only use an existing supplier's immutable origin. Never persist the draft.
    with transaction(app.state.url, readonly=True) as db:
        supplier = db.get('supplier', body.supplier_id)
    if not supplier['enabled']:
        return error(403, 'Supplier disabled')
    secret = body.api_key.get_secret_value()
    if not re.fullmatch(r'[!-~]{1,8192}', secret):
        return error(422, 'Invalid input')
    try:
        result = upstream.check(supplier, secret)
    except Exception:
        return error(502, 'Model list unavailable')
    return result


@app.post('/api/keys')
def add_key(body: Credential):
    with transaction(app.state.url) as db:
        db.get('supplier', body.supplier_id)
        key = dict(id=uuid4().hex, **body.model_dump(exclude={'api_key'}),
                   encrypted_key=encrypt(app.state.cipher, body.api_key.get_secret_value()))
        db.save('key', key)
        db.audit('key.create', key['id'])
    return public(key)


@app.patch('/api/keys/{ident}')
def edit_key(ident: str, body: dict):
    with transaction(app.state.url) as db:
        key = db.get('key', ident)
        if not body or body.get('supplier_id', key['supplier_id']) != key['supplier_id']:
            raise HTTPException(422, 'Invalid update')
        merged = {**{k: key[k] for k in Key.model_fields if k in key}, **body}
        rotate = 'api_key' in body
        if rotate:
            validated = Credential.model_validate(merged)
            key['encrypted_key'] = encrypt(app.state.cipher, validated.api_key.get_secret_value())
            key.pop('last_probe', None)
        else:
            validated = Key.model_validate(merged)
        key.update(validated.model_dump(exclude={'api_key'}))
        db.save('key', key)
        db.audit('key.rotate' if rotate else 'key.update', ident)
    return public(key)


class Probe(Input):
    model: Model | None = None


def manual(ident, probe=None):
    action = 'discover' if probe is None else 'probe'
    with transaction(app.state.url) as db:
        key = db.get('key', ident)
        supplier = db.get('supplier', key['supplier_id'])
        now = int(time.time())
        denied = reason(key, supplier, now)
        ledger, usage = read_usage(app.state.directory, now, ident)
        balance, budget = limits(key, usage.get(ident, Usage()), spent(key, now))
        model = None
        estimate = 0
        if probe is not None:
            model = probe.model or next(iter(key['models']), None)
            if not model or model not in key['models']:
                denied = 'model_not_authorized'
            plan = key.get('price_plans', {}).get(model)
            rates = plan['standard']['purchase'] if plan else dict(input=key['input_price'], output=key['output_price'])
            estimate = (32 * rates['input'] + 8 * rates['output']) / 1_000_000
        if ledger == 'unavailable':
            denied = 'ledger_unavailable'
        elif any(v is not None and (v == 0 or estimate > float(v)) for v in (balance, budget)):
            denied = 'insufficient_funds'
        if denied or not key['allow_probe']:
            db.audit(action, ident, False)
            return error(403, denied or 'probe_not_authorized')
        secret = decrypt(app.state.cipher, key['encrypted_key'])
        start = time.monotonic()
        try:
            result = upstream.check(supplier, secret, model)
        except Exception:
            result = None
        ok = result is not None
        if model:
            cost = None
            if ok and result['input_tokens'] is not None:
                cost = (result['input_tokens'] * rates['input'] +
                        result['output_tokens'] * rates['output']) / 1_000_000
                key['spent'] = spent(key, now) + cost
                key['day'] = now // 86400
                if key['balance'] is not None:
                    key['balance'] = max(0, key['balance'] - cost)
            key['last_probe'] = dict(at=now, ok=ok, model=model, cost=cost,
                                     latency_ms=int((time.monotonic() - start) * 1000))
            db.save('key', key)
        db.audit(action, ident, ok)
        if not ok:
            return error(502, 'Upstream check failed')
        return dict(ok=True, **result) if not model else {**key['last_probe'], **result}


@app.post('/api/keys/{ident}/discover')
def discover(ident: str, body: Input | None = None):
    return manual(ident)


@app.post('/api/keys/{ident}/probe')
def probe(ident: str, body: Probe | None = None):
    return manual(ident, body or Probe())


@app.post('/api/publish')
def publish():
    directory = app.state.directory
    with transaction(app.state.url) as db:
        directory.mkdir(parents=True, exist_ok=True)
        with round_lock(directory):
            isolated = quarantine()
            suppliers = {s['id']: s for s in db.all('supplier')}
            nodes = []
            now = int(time.time())
            for key in db.all('key'):
                supplier = suppliers[key['supplier_id']]
                if not reason(key, supplier, now) and key['models']:
                    decrypt(app.state.cipher, key['encrypted_key'])  # Verify before replacing a good file.
                    nodes.extend(deployments(key, supplier, isolated))
            from .billing import expressions
            try:
                expressions(nodes)
            except (KeyError, ValueError, ArithmeticError) as exc:
                raise HTTPException(422, 'Check Claude standard and fast prices and group ratios') from exc
            db.audit('publish', str(len(nodes)))
            store(directory / 'managed.json', nodes)
    return {'ok': True, 'published': len(nodes)}
