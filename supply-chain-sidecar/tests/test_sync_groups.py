import json
from pathlib import Path
import runpy

import httpx
import pytest
import yaml

from controller import sync_supply as s


def setup(tmp_path):
    path = tmp_path/'test.xlsx'
    runpy.run_path(str(Path(__file__).parent/'fixtures/make_workbook.py'))['create'](path)
    return (path, tmp_path/'suppliers.yaml', tmp_path/'config.yaml', tmp_path/'state')


def test_group_credentials_and_preview(tmp_path):
    paths = setup(tmp_path)
    spec = yaml.safe_load(Path('configs/suppliers.mock.yaml').read_text())
    spec['allow_lab_fallback'] = True
    spec['suppliers']['mock'].update(api_format='openai', key_mode='per_group_key',
        enabled_groups=['claude-of-', 'cl-cc-'], group_keys={'cl-cc-': 'LAB_KEY', 'claude-of-': {'api_key_env':'OFFICIAL_KEY'}})
    paths[1].write_text(yaml.safe_dump(spec))
    report = s.sync(*paths)
    assert report['tier_preview'] == {'premium':[2], 'standard':[], 'economy':[4]}
    assert report['skipped'] == [{'row':3,'reason':'group_not_enabled'}, {'row':5,'reason':'non_chat'}]
    rows = json.loads((paths[3]/'inventory.json').read_bytes())
    assert len({r['id'] for r in rows}) == 2 and {r['api_key_env'] for r in rows} == {'LAB_KEY', 'OFFICIAL_KEY'}
    assert all(r['upstream_model']=='claude-sonnet-4-5' and r['svip']==0.8 and r['tpm_wan']==10 for r in rows)
    assert yaml.safe_load(paths[2].read_bytes())['router_settings']['fallbacks'] == [{'tier-lab/claude-sonnet-4-5':['tier-official/claude-sonnet-4-5']}]
    live = paths[2].read_bytes()
    spec['suppliers']['mock']['brand'] = 'Other'
    paths[1].write_text(yaml.safe_dump(spec))
    assert s.sync(*paths,dry_run=True)['empty_inventory_guard']
    with pytest.raises(ValueError): s.sync(*paths)
    assert paths[2].read_bytes() == live


def test_gemini_and_model_override(monkeypatch):
    base = 'https://google.example.invalid/v1beta'
    spec = dict(api_base=base, api_format='gemini', discover_models=True, models=['gemini-text'], models_override={'group-':['gemini-text']})
    monkeypatch.setenv('GEMINI_KEY', 'secret-marker')
    client = httpx.Client
    def reply(req):
        assert str(req.url) == base+'/models' and req.headers['x-goog-api-key']=='secret-marker'
        return httpx.Response(200,json={'models':[{'name':'models/gemini-text','supportedGenerationMethods':['generateContent']}, {'name':'models/embedding','supportedGenerationMethods':['embedContent']}]})
    monkeypatch.setattr(s.httpx,'Client',lambda **kw:client(transport=httpx.MockTransport(reply),**kw))
    assert s.discover(base,'GEMINI_KEY','auto') == ('gemini', {'gemini-text'})
    def unavailable(*args): raise httpx.ConnectError('not available')
    monkeypatch.setattr(s,'discover',unavailable)
    assert s.resolve(spec,'group-','GEMINI_KEY',{}) == ('gemini',{'gemini-text'})
    with pytest.raises(ValueError): s.resolve(spec,'other-','GEMINI_KEY',{})


def test_example_and_no_plaintext_config(tmp_path):
    paths = setup(tmp_path)
    spec = yaml.safe_load(Path('configs/suppliers.example.yaml').read_text(encoding='utf-8'))
    mock = next(entry for entry in spec['suppliers'] if entry['name'] == 'mock')
    mock.update(api_format='openai', api_key='sk-private')
    with pytest.raises(ValueError, match='explicit environment reference'):
        s.inventory(s.load_rows(paths[0]),spec)
    mock['api_key'] = 'os.environ/MOCK_API_KEY'
    assert len(s.inventory(s.load_rows(paths[0]),spec)) == 3


def test_discovery_matches_brand_group_and_purpose(tmp_path, monkeypatch):
    paths = setup(tmp_path)
    spec = yaml.safe_load(Path('configs/suppliers.mock.yaml').read_text())
    del spec['suppliers']['mock']['models']
    monkeypatch.setattr(s, 'discover', lambda *_: ('openai', {'claude-of-claude-sonnet-4-5', 'claude-audio', 'gpt-4o'}))
    rows = s.inventory(s.load_rows(paths[0]),spec)
    assert [r['upstream_model'] for r in rows] == ['claude-of-claude-sonnet-4-5']
