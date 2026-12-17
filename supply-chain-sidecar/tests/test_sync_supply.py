import json
from pathlib import Path
import runpy

import httpx
import pytest
import yaml

from controller import sync_supply as s


def fixture(tmp_path):
    book = tmp_path/'book.xlsx'
    runpy.run_path(str(Path(__file__).parent/'fixtures/make_workbook.py'))['create'](book)
    manifest = tmp_path/'suppliers.yaml'
    spec = yaml.safe_load(Path('configs/suppliers.mock.yaml').read_text())
    spec['suppliers']['mock']['api_format'] = 'openai'
    manifest.write_text(yaml.safe_dump(spec))
    return book, manifest, tmp_path/'live.yaml', tmp_path/'state'


def test_sync_and_quarantine(tmp_path, monkeypatch):
    paths = fixture(tmp_path)
    _, _, live, state = paths
    monkeypatch.setenv('MOCK_API_KEY', 'private-canary-marker')
    report = s.sync(*paths, dry_run=True)
    assert report['active'] == 3 and not state.exists() and not live.exists()
    assert len(report['aliases']) == 3 and 'private-canary-marker' not in json.dumps(report)
    assert report == s.sync(*paths)
    first = live.read_bytes()
    inv = (state/'inventory.json').read_bytes()
    node = json.loads(inv)[0]
    assert node['upstream_model'].endswith('claude-sonnet-4-5')
    assert b'private-canary-marker' not in first + inv
    (state/'quarantine.json').write_text(json.dumps({node['id']: 'private-reason'}))
    report = s.sync(*paths)
    assert report['removed'] == [node['id']] and report['active'] == 2
    assert 'private-reason' not in json.dumps(report)
    assert (state/'last-known-good.yaml').read_bytes() == first and (state/'inventory.json').read_bytes() == inv
    assert not s.sync(*paths)['config_changed']
    current = live.read_bytes()
    (state/'quarantine.json').write_text('[]')
    with pytest.raises(ValueError): s.sync(*paths)
    assert live.read_bytes() == current


def test_redirect_never_followed_and_failed_discovery_preserves_live(tmp_path, monkeypatch):
    paths = fixture(tmp_path)
    _, manifest, live, state = paths
    s.sync(*paths)
    before = live.read_bytes()
    mock = yaml.safe_load(manifest.read_bytes())
    mock['suppliers']['mock']['api_format'] = 'auto'
    manifest.write_text(yaml.safe_dump(mock))
    requests = []
    def handler(req):
        requests.append(req)
        return httpx.Response(302, headers={'Location': 'https://not-allowed.invalid/v1/models'})
    client_type = httpx.Client
    monkeypatch.setattr(s.httpx, 'Client', lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv('MOCK_API_KEY', 'fixture-only')
    with pytest.raises(httpx.HTTPStatusError): s.sync(*paths)
    assert [str(r.url) for r in requests] == [s.MOCK+'/models'] and live.read_bytes() == before
    mock['suppliers']['mock']['api_base'] = 'https://not-allowed.invalid/v1'
    manifest.write_text(yaml.safe_dump(mock))
    with pytest.raises(ValueError): s.sync(*paths)
    assert len(requests) == 1


def test_native_discovery_uses_only_the_approved_endpoint(tmp_path, monkeypatch):
    paths = fixture(tmp_path)
    _, manifest, _, _ = paths
    spec = yaml.safe_load(manifest.read_bytes())
    spec['suppliers']['mock']['api_format'] = 'auto'
    requests = []
    def handler(req):
        requests.append(req)
        if 'authorization' in req.headers:
            return httpx.Response(401)
        assert req.headers['x-api-key'] == 'fixture-only'
        return httpx.Response(200, json={'data': [{'type': 'model', 'id': m} for m in ('claude-sonnet-4-5', 'unapproved')]})
    client_type = httpx.Client
    monkeypatch.setattr(s.httpx, 'Client', lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv('MOCK_API_KEY', 'fixture-only')
    nodes = s.inventory(s.load_rows(paths[0]), spec)
    assert len(nodes) == 3 and {n['api_format'] for n in nodes} == {'anthropic'}
    assert {n['model'] for n in nodes} == {'claude-sonnet-4-5'}
    assert [str(r.url) for r in requests] == [s.MOCK+'/models'] * 2


def test_stability_gate_preserves_audit_before_discovery(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    paths = fixture(tmp_path)
    book = load_workbook(paths[0])
    sheet = book['Sheet1']
    for row, value in enumerate((None, '101%', 'NaN'), 2):
        sheet.cell(row, 5).value = value
    book.save(paths[0])
    book.close()
    monkeypatch.setattr(s, 'resolve', lambda *_: pytest.fail('ineligible row reached discovery'))
    report = s.sync(*paths, dry_run=True)
    assert report['inventory'] == report['active'] == 0
    assert report['skipped'][:3] == [dict(row=2, reason='missing_stability'),
                                     dict(row=3, reason='invalid_stability'),
                                     dict(row=4, reason='invalid_stability')]


def test_real_sheet_if_present():
    path = Path(__file__).resolve().parents[2]/'1205报价表.xlsx'
    if not path.exists(): pytest.skip('real procurement catalog not mounted')
    rows = s.load_rows(path)
    assert len(rows) == 114
    assert rows[0]['brands'] == ['gemini', 'google']
    assert {tier: sum(r['tier'] == tier for r in rows) for tier in ('premium','standard','economy',None)} == {
        'premium': 42, 'standard': 49, 'economy': 11, None: 12}
    by_prefix = {r['prefix']: r for r in rows if r['brand'] == 'claude'}
    assert by_prefix['cl-cc1-']['tpm'] == 50_000_000
    assert by_prefix['cl-cc-']['tier'] == 'economy'
