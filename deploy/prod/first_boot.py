"""Render only the private GMpay bootstrap services. No host secrets interpolated."""
from pathlib import Path
import sys
import yaml


def render():
    root = Path(__file__).resolve().parents[2]
    prod = yaml.safe_load((root / 'docker-compose.prod.yml').read_text(encoding='utf-8'))
    services = {name: prod['services'][name] for name in ('postgres', 'epusdt')}
    services['epusdt']['ports'] = ['127.0.0.1:13004:8000']
    return {'name': prod['name'], 'services': services,
            'networks': {'internal': prod['networks']['internal']},
            'volumes': {name: prod['volumes'][name] for name in ('postgres-data', 'epusdt-data')}}


if __name__ == '__main__':
    yaml.safe_dump(render(), sys.stdout, sort_keys=False)
