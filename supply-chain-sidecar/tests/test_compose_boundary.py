"""Read-only Compose contract: no database, gateway or payment service takeover."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
OVERLAY = 'supply-chain-sidecar/docker-compose.supply.yml'


def _config(*files):
    args = ['docker', 'compose', '--profile', 'test']
    for filename in files:
        args.extend(('-f', filename))
    # Do not interpolate secret values or dump rendered service environments on failure.
    args.extend(('config', '--no-interpolate', '--no-env-resolution', '--format', 'json'))
    result = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=30)
    if result.returncode:
        pytest.fail('Compose could not render the assembly (no config or environment printed).')
    return json.loads(result.stdout)


@pytest.mark.skipif(not shutil.which('docker') or not (ROOT / 'docker-compose.yml').is_file(), reason='requires host checkout and Docker Compose CLI')
def test_overlay_preserves_existing_services_and_limits_network_access():
    baseline = _config('docker-compose.yml')['services']
    merged = _config('docker-compose.yml', OVERLAY)['services']
    changed = [name for name, value in baseline.items() if merged.get(name) != value]
    assert not changed, 'overlay redefined existing services: ' + ', '.join(changed)
    for name in ('litellm', 'supply-redis', 'mock-upstream', 'supply-controller'):
        service = merged[name]
        assert not service.get('privileged'), name
        assert service.get('network_mode') != 'host', name
        assert not any('docker.sock' in str(volume) for volume in service.get('volumes', [])), name
        for port in service.get('ports', []):
            assert isinstance(port, dict) and port.get('host_ip') in ('127.0.0.1', '::1'), name
    assert 'internal' in merged['litellm']['networks']
    assert not set(merged['supply-redis']['networks']).intersection(baseline['new-api']['networks'])
    assert 'test' in merged['mock-upstream']['profiles']
