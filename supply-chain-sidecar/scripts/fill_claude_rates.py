"""Run from the controller with python -m scripts.fill_claude_rates. No publish."""
import argparse
import os
from manager.db import transaction
from manager.domain import Key
from scripts.claude_rates import rates


def fill(db, apply=False):
    templates = rates()
    targets = {}
    for key in db.all('key'):
        purpose = key['purpose']
        if not key['enabled'] or purpose not in templates or not set(key['models']).intersection(templates[purpose]):
            continue
        if purpose in targets or set(key['models']) != set(templates[purpose]):
            raise ValueError('Unexpected model or key selection')
        supplier = db.get('supplier', key['supplier_id'])
        if not supplier['enabled'] or supplier['api_format'] != 'anthropic':
            raise ValueError('Expected active Anthropic supplier')
        if key.get('price_plans') and key['price_plans'] != templates[purpose]:
            raise ValueError('Existing custom rates; refusing overwrite')
        targets[purpose] = key
    if targets.keys() != templates.keys():
        raise ValueError('Expected both Coding and Distill')
    for purpose, key in targets.items():
        if key.get('price_plans'):
            continue
        key['price_plans'] = templates[purpose]
        Key.model_validate({k: key[k] for k in Key.model_fields if k in key})
        if apply:
            db.save('key', key)
            db.audit('key.update', key['id'])
            if db.get('key', key['id'])['price_plans'] != templates[purpose]:
                raise ValueError('Price readback mismatch')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    apply = parser.parse_args().apply
    with transaction(os.environ['SUPPLY_DATABASE_URL'], readonly=not apply) as db:
        fill(db, apply)
    print('Saved and verified' if apply else 'Dry run passed')
