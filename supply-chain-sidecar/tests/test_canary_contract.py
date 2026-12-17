import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from redis import Redis

from controller.canary_probe import CASES, baseline, check, counts, excess
from controller.quarantine import apply, round_lock
from controller.service import LeaseLost, scheduled
from mock.mock_upstream import app


def test_strict_double_threshold(monkeypatch):
    assert not excess(460, 400)  # exactly 15%, more than 30
    assert not excess(130, 100)  # more than 15%, exactly 30
    assert excess(461, 400) and excess(131, 100)
    monkeypatch.setenv('SUPPLY_CANARY_PERCENT', '40')
    monkeypatch.setenv('SUPPLY_CANARY_TOKENS', '39')
    assert not excess(140, 100) and excess(141, 100)


def test_protocol_calibration(monkeypatch):
    row = {'upstream_model': 'gpt-4', 'id': 'route'}
    monkeypatch.setenv('SUPPLY_CANARY_OPENAI_OVERHEAD', '13')
    assert counts(row, 'openai', 'upstream') == [baseline(p) + 13 for p, _ in CASES]
    assert counts(row, 'anthropic', 'upstream') is None
    monkeypatch.setenv('SUPPLY_CANARY_BASELINES', '{"route":[271,278]}')
    assert counts(row, 'anthropic', 'upstream') == [271, 278]


def test_uncalibrated_never_quarantines(tmp_path, monkeypatch):
    monkeypatch.setenv('KEY', 'fixture')
    row = dict(api_format='gemini', api_base='https://fixture.invalid', upstream_model='gemini-2.5-flash', api_key_env='KEY')
    for _ in range(2):
        result = check(row, None)
        assert result == 'INCONCLUSIVE'
        apply(tmp_path, {'id': result}, None, None)
    assert not (tmp_path / 'quarantine.json').exists()


def test_gemini_and_micro_both_signals(monkeypatch):
    monkeypatch.setenv('KEY', 'fixture')
    model = 'cl-cc-gemini-2.5-flash'
    row = dict(api_format='gemini', api_base='http://mock-upstream', upstream_model=model, api_key_env='KEY')
    endpoint = '/v1beta/models/' + model + ':generateContent'
    with TestClient(app) as server:
        server.post('/admin/reset')
        names = {m['id'] for m in server.get('/v1/models').json()['data']}
        assert {'gemini-2.5-flash', 'gpt-4', 'claude-sonnet-4-5'} <= names
        def send(req):
            assert req.url.path == endpoint and not req.url.query
            assert req.headers['x-goog-api-key'] == 'fixture'
            r = server.post(endpoint, json=json.loads(req.content))
            return httpx.Response(r.status_code, content=r.content)
        with httpx.Client(transport=httpx.MockTransport(send)) as client:
            assert check(row, client) == 'ok'
            server.post('/admin/mode', json={'target': 'cl-cc-', 'mode': 'micro'}).raise_for_status()
            assert check(row, client) == 'quality:token_excess'
        for prompt, _ in CASES:
            obj = server.post(endpoint, json={'contents': [{'parts': [{'text': prompt}]}]}).json()
            used = obj['usageMetadata']['promptTokenCount']
            assert used == 280 * 140 // 100 and excess(used, baseline(prompt) + 7)
            with pytest.raises(json.JSONDecodeError):
                json.loads(obj['candidates'][0]['content']['parts'][0]['text'])


def test_cross_process_round_lock(tmp_path):
    code = ('from controller.quarantine import round_lock;from pathlib import Path;import sys\n'
            'try:\n with round_lock(Path(sys.argv[1])): pass\nexcept OSError: sys.exit(23)')
    cmd = [sys.executable, '-c', code, str(tmp_path)]
    with round_lock(tmp_path):
        assert subprocess.run(cmd).returncode == 23
    assert subprocess.run(cmd).returncode == 0


@pytest.mark.skipif(not os.getenv('CANARY_TEST_REDIS'), reason='requires disposable test Redis')
def test_real_redis_lease_and_slot():
    # Use a disposable empty DB only; never connect to the deployment Redis implicitly.
    with Redis.from_url(os.environ['CANARY_TEST_REDIS']) as client:
        assert client.dbsize() == 0
        def contender(guard):
            guard()
            assert not scheduled(client, probe=lambda **kw: pytest.fail('second owner'))
            client.set('supply:canary:lease', 'successor', ex=30)
            with pytest.raises(LeaseLost):
                guard()
        assert scheduled(client, contender)
        assert client.get('supply:canary:lease') == b'successor'
        client.delete('supply:canary:lease')
        assert not scheduled(client, probe=lambda **kw: pytest.fail('duplicate quarter-hour'))
