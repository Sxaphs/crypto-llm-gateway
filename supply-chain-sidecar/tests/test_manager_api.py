import base64
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from manager import app as api, db


@pytest.fixture
def client(monkeypatch, tmp_path):
    # No process configuration, network, PostgreSQL or shared state needed.
    monkeypatch.setattr(api, 'os', SimpleNamespace(environ={
        'SUPPLY_ADMIN_TOKEN': 'mock-admin', 'SUPPLY_ENCRYPTION_KEY': 'ab' * 32,
        'SUPPLY_DATABASE_URL': 'postgresql://example.invalid/supply', 'SUPPLY_STATE': str(tmp_path)}))
    path = tmp_path / 'mock.sqlite'

    class Connection(sqlite3.Connection):
        info = SimpleNamespace(dbname='supply')
        busy = False

        def execute(self, sql, params=()):
            if sql.startswith('SET TRANSACTION') or sql.startswith('SELECT pg_advisory'):
                return
            if sql.startswith('SELECT pg_try'):
                return super().execute('SELECT ?', (not self.busy,))
            sql = sql.replace('bigint GENERATED ALWAYS AS IDENTITY', 'INTEGER')
            return super().execute(sql.replace('%s', '?'), params)

        def __exit__(self, *args):
            super().__exit__(*args)
            self.close()

    monkeypatch.setattr(db.psycopg, 'connect', lambda *a, **kw: sqlite3.connect(path, factory=Connection))
    send = Mock(side_effect=AssertionError('Unexpected upstream request'))
    monkeypatch.setattr(api.upstream, 'send', send)
    with TestClient(api.app, headers={'Authorization': 'Bearer mock-admin'}) as c:
        c.send_mock = send
        c.connection = Connection
        yield c


def test_fill_claude_rates(client):
    from scripts.fill_claude_rates import fill
    from scripts.claude_rates import rates
    supplier = client.post('/api/suppliers', json=dict(name='mock', base_url='https://mock.invalid', api_format='anthropic')).json()
    for purpose, models in rates().items():
        res = client.post('/api/keys', json=dict(name=purpose, supplier_id=supplier['id'], tier='official', purpose=purpose,
            models=list(models), enabled=True, api_key='mock-only', allow_batch=purpose == 'distill'))
        assert res.status_code == 200
    with db.transaction(api.app.state.url) as store:
        fill(store)
        assert not any(k['price_plans'] for k in store.all('key'))
        fill(store, True)
        fill(store, True)
        assert {k['purpose']: k['price_plans'] for k in store.all('key')} == rates()
        assert len([e for e in store.events() if e['action'] == 'key.update']) == 2


def test_draft_discovery(client):
    supplier = client.post('/api/suppliers', json=dict(name='mock', base_url='https://mock.invalid', api_format='openai')).json()
    body = dict(supplier_id=supplier['id'], api_key='draft-only')
    before = client.get('/api/overview').json()
    assert client.post('/api/discover', json=body, headers={'Authorization': ''}).status_code in (401, 403)
    client.send_mock.assert_not_called()
    client.send_mock.side_effect = None
    client.send_mock.return_value = {'data': [{'id': m} for m in ['foo', 'foo', 'draft-only', 'bar']]}
    assert client.post('/api/discover', json=body).json() == {'models': ['bar', 'foo']}
    assert client.get('/api/overview').json() == before
    client.send_mock.side_effect = ValueError('draft-only')
    result = client.post('/api/discover', json=body)
    assert result.status_code == 502 and 'draft-only' not in result.text
    client.patch('/api/suppliers/' + supplier['id'], json={'enabled': False})
    assert client.post('/api/discover', json=body).status_code == 403
    assert client.send_mock.call_count == 2


def create(c, **changes):
    supplier = c.post('/api/suppliers', json=dict(name='mock', base_url='https://mock.invalid',
                                                  api_format='openai')).json()
    fields = dict(name='primary', supplier_id=supplier['id'], tier='vip', purpose='coding',
                  models=['bar', 'foo'], enabled=True, api_key='mock-secret', balance=1,
                  daily_budget=2, input_price=2, output_price=3, expires_at='2099-01-01T00:00:00Z')
    response = c.post('/api/keys', json={**fields, **changes})
    assert response.status_code == 200, response.text
    assert 'mock-secret' not in response.text
    return '/api/keys/' + response.json()['id']


def test_auth_redaction(client):
    assert client.get('/api/overview', headers={'Authorization': 'wrong'}).status_code == 401
    assert client.post('/api/publish', headers={'Authorization': ''}).status_code == 401
    for origin in ('http://mock.invalid', 'https://127.0.0.1', 'https://mock.invalid/?mock-secret'):
        r = client.post('/api/suppliers', json=dict(name='test', base_url=origin, api_format='openai'))
        assert r.status_code == 422 and 'mock-secret' not in r.text
    path = create(client, max_parallel=None, rpm=None, tpm=None, input_price=None)
    for data in ({'api_key': 'mock-secret\n'}, {'supplier_id': 'bogus'}, {'allow_batch': True}, {'models': ['..']}):
        r = client.patch(path, json=data)
        assert r.status_code == 422 and 'mock-secret' not in r.text
    overview = client.get('/api/overview')
    assert not any(s in overview.text for s in ('mock-secret', 'encrypted_key', 'mock-admin'))
    assert overview.json()['keys'][0]['expires_at'] == '2099-01-01T00:00:00Z'
    client.send_mock.assert_not_called()


def test_snapshot_rotation_quarantine(client, tmp_path):
    path = create(client)
    snapshot = tmp_path / 'managed.json'
    assert not snapshot.exists()
    assert client.post('/api/publish').json()['published'] == 2
    a, b = json.loads(snapshot.read_text())
    assert a['key_id'] == b['key_id'] == path.split('/')[-1]
    assert a['api_key_env'] != b['api_key_env'] and a['id'] != b['id']
    assert a['expires_at'] == 4070908800 and a['api_base'] == 'https://mock.invalid'
    assert set(a) == set('id key_id api_base api_format model upstream_model api_key_env encrypted_key purpose tier max_parallel rpm tpm expires_at daily_budget balance input_price output_price allow_probe allow_batch'.split())
    assert client.patch(path, json={'api_key': 'new-secret'}).is_success
    (tmp_path / 'quarantine.json').write_text(json.dumps({b['id']: 'quality'}))
    assert client.post('/api/publish').json()['published'] == 1
    new, = json.loads(snapshot.read_text())
    assert new['id'] == a['id'] and new['encrypted_key'] != a['encrypted_key']
    raw = base64.b64decode(new['encrypted_key'])
    assert AESGCM(bytes.fromhex('ab' * 32)).decrypt(raw[:12], raw[12:], None) == b'new-secret'
    assert 'new-secret' not in snapshot.read_text() + client.get('/api/overview').text
    assert client.patch(path, json={'enabled': False}).is_success
    assert client.post('/api/publish').json()['published'] == 0
    assert json.loads(snapshot.read_text()) == []
    client.send_mock.assert_not_called()


@pytest.mark.parametrize('change', [{'balance': 0}, {'daily_budget': 0}, {'expires_at': 1},
                                    {'purpose': 'distill'}, {'enabled': False}])
def test_blocked(client, change):
    path = create(client, allow_probe=True, **change)
    assert client.post(path + '/probe').status_code == 403
    assert client.post(path + '/discover').status_code == 403
    assert client.post('/api/publish').json()['published'] == 0
    client.send_mock.assert_not_called()


def test_manual(client):
    path = create(client)
    assert client.post(path + '/probe').status_code == 403
    assert client.patch(path, json={'allow_probe': True}).is_success
    assert client.post(path + '/probe', json={'models': ['foo', 'bar']}).status_code == 422
    assert client.post(path + '/probe', json={'model': 'other'}).status_code == 403
    client.connection.busy = True
    assert client.post(path + '/probe').status_code == 409
    client.connection.busy = False
    client.send_mock.assert_not_called()
    client.send_mock.side_effect = [{'data': [{'id': 'other'}, {'id': 'mock-secret'}]},
                                    {'choices': [{'message': {'content': 'OK'}}],
                                     'usage': {'prompt_tokens': 5, 'completion_tokens': 1}},
                                    ValueError('mock-secret')]
    assert client.post(path + '/discover').json()['models'] == ['other']
    assert client.post(path + '/probe', json={'model': 'other'}).status_code == 403
    assert client.post(path + '/probe').json()['cost'] == 13 / 1e6
    r = client.post(path + '/probe')
    assert r.status_code == 502 and 'mock-secret' not in r.text
    assert client.send_mock.call_count == 3
    data = client.get('/api/overview').json()
    assert data['monitoring'][0]['probe_cost_today'] == 13 / 1e6
    assert 'probe_failed' in [a['code'] for a in data['alerts']]
    assert data['audit'][0]['ok'] is False


def test_runtime_usage_read_only(client, tmp_path, monkeypatch):
    from contextlib import closing
    from managed_runtime.ledger import Ledger
    start = 20000 * 86400
    monkeypatch.setattr(api.time, 'time', lambda: start + 60)
    path = create(client, balance=2, daily_budget=1, allow_probe=True)
    key = path.split('/')[-1]
    ledger = tmp_path / 'runtime.sqlite3'
    assert client.get('/api/overview').json()['ledger_status'] == 'missing'
    assert not ledger.exists()
    with closing(Ledger(ledger).db) as conn:
        with conn:
            conn.executemany('INSERT INTO usage VALUES(?,?,?,1,2,?,?)', [
                (key, 'a', start - .1, 800000000, 'ok'),
                (key, 'b', start, 500000000, 'ok'),
                (key, 'a', start + 1, 100000000, 'failed'),
                (key, 'b', start + 2, 100000000, 'unknown'),
                (key, 'a', start + 3, 100000000, 'reserved'),
                ('other', 'c', start + 4, 1000000000, 'ok')])
        for _ in range(2):
            data = client.get('/api/overview').json()
            assert data['ledger_status'] == 'ready'
            m, = data['monitoring']
            assert (m['business_cost_today'], m['business_cost_total']) == (.5, 1.3)
            assert (m['runtime_cost_today'], m['runtime_cost_total']) == (.8, 1.6)
            assert (m['remaining_daily_budget'], m['remaining_balance']) == (.2, .4)
            assert {a['code'] for a in data['alerts']} == {'budget_warning', 'low_balance'}
            assert client.post('/api/publish').json()['published'] == 2
            for node in json.loads((tmp_path / 'managed.json').read_text()):
                assert (node['balance'], node['daily_budget']) == (2, 1)
        assert conn.execute("SELECT count(*) FROM usage WHERE status='reserved'").fetchone() == (1,)
        client.send_mock.side_effect = [{'choices': [{'message': {'content': 'OK'}}],
                                        'usage': {'prompt_tokens': 50000, 'completion_tokens': 0}}]
        assert client.post(path + '/probe').json()['cost'] == .1
        data = client.get('/api/overview').json()
        assert data['keys'][0]['balance'] == 1.9
        assert data['monitoring'][0]['remaining_balance'] == .3
        assert data['monitoring'][0]['remaining_daily_budget'] == .1
        with conn:
            conn.execute("UPDATE usage SET status='ok', nano_usd=400000000 WHERE status='reserved'")
        data = client.get('/api/overview').json()
        assert data['monitoring'][0]['remaining_balance'] == 0
        assert {a['code'] for a in data['alerts']} == {'budget_exhausted', 'insufficient_funds'}
        assert client.post(path + '/probe').status_code == 403
        assert client.send_mock.call_count == 1


def test_runtime_unreadable(client, tmp_path):
    path = create(client, allow_probe=True)
    (tmp_path / 'runtime.sqlite3').write_bytes(b'not a valid ledger')
    data = client.get('/api/overview').json()
    assert data['ledger_status'] == 'unavailable'
    assert data['monitoring'][0]['remaining_balance'] is None
    assert data['alerts'][0]['code'] == 'ledger_unavailable'
    assert client.post(path + '/probe').status_code == 403
    client.send_mock.assert_not_called()
