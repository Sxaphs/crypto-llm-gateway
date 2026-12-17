import json
from pathlib import Path
import runpy

import pytest
import yaml

from controller.sync_supply import supplier_specs, sync


@pytest.mark.parametrize('entries', [
    [{'name': 'mock'}, {'name': 'mock'}], [{}], {'mock': {'name': 'other'}},
    [{'name': 'mock', 'base_url': 'a', 'api_base': 'b'}],
    [{'name': 'mock', 'auth_mode': 'single_key_prefix', 'mode': 'per_group_key'}],
    [{'name': 'mock', 'api_key': '${KEY}', 'api_key_env': 'OTHER'}],
    [{'name': 'mock', 'api_key': 'MAYBE_PLAINTEXT'}],
    [{'name': 'mock', 'group_keys': {'unused': 'sk-not-a-reference'}}],
])
def test_reject_ambiguous_or_literal(entries):
    with pytest.raises(ValueError):
        list(supplier_specs(entries))


@pytest.mark.parametrize('ref', ['${MOCK_API_KEY}', 'os.environ/MOCK_API_KEY', {'env': 'MOCK_API_KEY'}, {'api_key_env': 'MOCK_API_KEY'}])
def test_new_syntax_equivalent_to_e2e_fixture(tmp_path, monkeypatch, ref):
    paths = (tmp_path/'book.xlsx', tmp_path/'suppliers.yaml', tmp_path/'live.yaml', tmp_path/'state')
    book, manifest, live, state = paths
    runpy.run_path('tests/fixtures/make_workbook.py')['create'](book)
    manifest.write_bytes(Path('scripts/suppliers.fixture.json').read_bytes())
    assert sync(*paths)['active'] == 6
    before = [p.read_bytes() for p in (live, state/'inventory.json', state/'last-known-good.yaml')]
    item = json.loads(manifest.read_bytes())['suppliers']['mock']
    item.update(name='mock', base_url=item.pop('api_base'), auth_mode='single_key_prefix', api_key=ref)
    del item['api_key_env']
    manifest.write_text(yaml.safe_dump({'suppliers': [item]}))
    monkeypatch.setenv('MOCK_API_KEY', 'sk-no-persistence-marker')
    report = sync(*paths)
    after = [p.read_bytes() for p in (live, state/'inventory.json', state/'last-known-good.yaml')]
    assert not report['config_changed'] and before == after
    assert b'sk-no-persistence-marker' not in b''.join(after) + json.dumps(report).encode()
    manifest.write_text('suppliers:\n  mock: {}\n  mock: {}\n')
    with pytest.raises(ValueError, match='duplicate manifest key'):
        sync(*paths)
    assert live.read_bytes() == before[0]
