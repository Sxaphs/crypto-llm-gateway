import json
import io
import pytest
from managed_runtime import health


def test_live_inventory(tmp_path, monkeypatch):
    monkeypatch.setenv('SUPPLY_STATE', str(tmp_path))
    monkeypatch.setenv('LITELLM_MASTER_KEY', 'dummy')
    row = dict(id='a', key_id='k', purpose='coding', tier='official', resource='Provider B', model='claude-sonnet-4-6', expires_at=None)
    (tmp_path/'managed.json').write_text(json.dumps([row,dict(row,id='b',resource='Provider D',expires_at=1)]))
    assert not health.expected([row], {'k'}, 2)
    live = {'data':[{'id':'coding-official/claude-sonnet-4-6'}]}
    class Local:
        def open(self, req, timeout):
            return io.BytesIO(json.dumps(live).encode())
    monkeypatch.setattr(health, 'build_opener', lambda *_: Local())
    with pytest.raises(SystemExit, match='missing=1 extra=1'):
        health.main()
    live['data'][0]['id']='coding-beta/claude-sonnet-4-6'
    health.main()
