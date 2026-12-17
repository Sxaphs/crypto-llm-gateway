"""Operator-only release of one reviewed deployment; never clear the whole quarantine."""
import argparse
import os
from pathlib import Path

from .quarantine import load, render, round_lock, store


def release(state: Path, node: str, sync=render):
    with round_lock(state):
        path = state / 'quarantine.json'
        quarantine = load(path, {})
        if node not in quarantine:
            raise ValueError('deployment not quarantined')
        if node in load(state / 'canary.json', {}).get('add', {}):
            raise ValueError('pending isolation publication; finish canary round first')
        if node not in {i['id'] for i in load(state / 'inventory.json', [])}:
            raise ValueError('deployment no longer in authorized inventory')
        store(path, {key: reason for key, reason in quarantine.items() if key != node})
        try:
            sync()
        except Exception:
            store(path, quarantine)
            sync()
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deployment_id')
    args = parser.parse_args()
    release(Path(os.environ.get('SUPPLY_STATE', '/supply/state')), args.deployment_id)
    print('Release rendered; verify proxy readiness before restoring traffic.')
