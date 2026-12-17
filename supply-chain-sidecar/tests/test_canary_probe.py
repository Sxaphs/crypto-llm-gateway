import json

import httpx
import pytest
from fastapi.testclient import TestClient

from controller.canary_probe import check
from controller.quarantine import apply, load
from mock.mock_upstream import app

GROUPS = ['claude-of-', 'cl-cc1-', 'cl-cc-']


@pytest.mark.parametrize('fmt', ['anthropic', 'openai'])
@pytest.mark.parametrize('mode,verdict', [('ok', 'ok'), ('429', 'network:http_429'),
        ('502', 'network:http_502'), ('micro', 'quality:token_excess'), ('bad_json', 'quality:json')])
def test_wire(fmt, mode, verdict, monkeypatch):
    monkeypatch.setenv('CANARY_FIXTURE_KEY', 'private-fixture')
    with TestClient(app) as server:
        server.post('/admin/reset')
        server.post('/admin/mode', json={'target': GROUPS[2], 'mode': mode}).raise_for_status()
        model = GROUPS[2] + 'claude-sonnet-4-5'
        def send(request):
            if fmt == 'openai':
                assert request.url.path == '/v1/chat/completions'
                assert request.headers['authorization'] == 'Bearer private-fixture'
            else:
                assert request.url.path == '/v1/messages'
                assert request.headers['x-api-key'] == 'private-fixture'
            assert json.loads(request.content)['model'] == model
            r = server.post(request.url.path, json=json.loads(request.content))
            return httpx.Response(r.status_code, content=r.content)
        row = dict(api_base='http://mock-upstream/v1', upstream_model=model, api_format=fmt, api_key_env='CANARY_FIXTURE_KEY')
        with httpx.Client(transport=httpx.MockTransport(send)) as client:
            assert check(row, client) == verdict
        stats = server.get('/admin/stats').json()
        assert stats['calls'][model] == (2 if mode == 'ok' else 1)
        assert 'private-fixture' not in str(stats)


def test_streak_is_per_node_and_network_breaks_it(tmp_path):
    a, b, c = GROUPS
    bad = 'quality:json'
    events, syncs = [], []
    def round_(outcomes):
        apply(tmp_path, outcomes, lambda *args: not events.append(args), lambda: syncs.append(1))
    round_({a: bad, b: 'ok', c: bad})
    round_({a: 'network:timeout', b: bad, c: bad})
    round_({a: bad, b: 'ok'})
    assert load(tmp_path / 'quarantine.json', {}) == {c: bad}
    assert events == [(c, bad)] and syncs == [1]


def test_retry_render_before_alert(tmp_path):
    bad = {'n': 'quality:token_excess'}
    def fail():
        raise RuntimeError
    apply(tmp_path, bad, None, fail)
    with pytest.raises(RuntimeError):
        apply(tmp_path, bad, None, fail)
    events = []
    apply(tmp_path, {}, lambda *args: not events.append(args), lambda: None)
    assert events == list(bad.items())
    assert load(tmp_path / 'quarantine.json', {}) == bad
