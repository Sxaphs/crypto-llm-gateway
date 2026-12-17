from contextlib import closing
import json
import sqlite3

from test_manager_api import client, create
from manager import app as api


RATES = dict(input=5, output=7, write_5m=4.5, write_1h=9, cache_read=0)
PAIR = dict(purchase=RATES, sale=dict(RATES, input=8))
PLANS = {'foo': dict(standard=PAIR, fast=PAIR, batch=PAIR)}


def test_plan_roundtrip(client, tmp_path):
    path = create(client, price_plans=PLANS, allow_probe=True)
    assert client.patch(path, json={'rpm': 20}).json()['price_plans'] == PLANS
    assert client.get('/api/overview').json()['keys'][0]['price_plans'] == PLANS
    assert client.post('/api/publish').json()['published'] == 2
    snapshot = tmp_path / 'managed.json'
    assert all(n['price_plans'] == PLANS for n in json.loads(snapshot.read_text()))
    client.send_mock.side_effect = [{'choices': [{'message': {'content': 'OK'}}],
                                    'usage': {'prompt_tokens': 5, 'completion_tokens': 1}}]
    assert client.post(path + '/probe', json={'model': 'foo'}).json()['cost'] == 32 / 1e6
    assert client.patch(path, json={'price_plans': {}}).is_success
    assert client.post('/api/publish').is_success
    assert all('price_plans' not in n for n in json.loads(snapshot.read_text()))


def test_plan_invalid(client):
    path = create(client)
    bad = [{'fast': PAIR}, {'standard': PAIR, 'other': PAIR}, {'standard': {'purchase': RATES}},
           {'standard': dict(PAIR, sale={})}]
    for value in (True, None, -1, '3'):
        bad.append({'standard': dict(PAIR, purchase=dict(RATES, input=value))})
    for modes in bad:
        assert client.patch(path, json={'price_plans': {'foo': modes}}).status_code == 422
    assert client.patch(path, json={'price_plans': {'Foo': PLANS['foo']}}).status_code == 422
    assert client.get('/api/overview').json()['keys'][0]['price_plans'] == {}


def test_legacy_key_and_meter(client, tmp_path):
    path = create(client)
    ident = path.split('/')[-1]
    with api.transaction(api.app.state.url) as db:
        old = db.get('key', ident)
        old.pop('price_plans')
        db.save('key', old)
    assert client.get('/api/overview').json()['keys'][0]['price_plans'] == {}
    assert client.post('/api/publish').json()['published'] == 2
    assert client.patch(path, json={'price_plans': PLANS}).is_success
    details = json.dumps(dict(mode='fast', purchase_nano=12, sale_nano=20,
                              counts=dict(input=5, output=1, cache_read=7, write_5m=2, write_1h=3)))
    with closing(sqlite3.connect(tmp_path / 'runtime.sqlite3')) as db, db:
        db.execute('CREATE TABLE usage(key_id, started, nano_usd, status)')
        db.execute('CREATE TABLE meter(ticket INTEGER PRIMARY KEY, details TEXT)')
        for i, key in enumerate([ident, 'other', ident, ident], 1):
            db.execute("INSERT INTO usage VALUES (?,1,12,'ok')", (key,))
            db.execute('INSERT INTO meter VALUES (?,?)', (i, details if i != 4 else '{'))
    data = client.get('/api/overview').json()
    assert data['keys'][0]['metrics'] == data['monitoring'][0]['metrics'] == dict(
        purchase_nano=24, sale_nano=40, input=10, cache_read=14, write_5m=4, write_1h=6)
    assert data['monitoring'][0]['runtime_cost_total'] == 36 / 1e9
