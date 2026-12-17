"""Stage the four trial profiles only. Do not publish shared billing groups."""
import argparse
import os
from manager.db import transaction
from manager.domain import Key
from scripts.vendor_claude_rates import catalog

LABELS = {'Provider-A': 'Provider A', 'Provider-B': 'Provider B', 'Provider-C': 'Provider C', 'Provider-D': 'Provider D'}


def configure(db, apply=False):
    prices = catalog()
    keys = [k for k in db.all('key') if k['name'] in LABELS]
    if len(keys) != 4 or {k['name'] for k in keys} != LABELS.keys():
        raise ValueError('Missing or ambiguous trial resources')
    for k in keys:
        name = k['name']
        zl = name == 'Provider-C'
        plan = prices[name]['price_plans']
        supplier = db.get('supplier', k['supplier_id'])
        if supplier['api_format'] != 'anthropic' or not supplier['enabled'] or set(k['models']) != set(plan):
            raise ValueError('Supplier or model selection changed')
        if k['purpose'] != ('distill' if zl else 'coding') or k['allow_batch'] != zl:
            raise ValueError('Usage mismatch')
        previous = {m: {mode: dict(purchase=p['purchase'], sale=p['purchase']) for mode, p in modes.items()} for m, modes in plan.items()}
        if k.get('price_plans') and k['price_plans'] not in (plan, previous):
            raise ValueError('Custom pricing exists')
        update = dict(resource=LABELS[name], price_plans=plan, max_parallel=8 if zl else 1)
        if k.get('balance') is None:
            update['balance'] = 30
        if zl:
            update.update(rpm=2000, tpm=20_000_000)
        changed = any(k.get(field) != value for field, value in update.items())
        k.update(update)
        Key.model_validate({field:k[field] for field in Key.model_fields if field in k})
        if apply and changed:
            db.save('key',k)
            db.audit('key.update',k['id'])
            if db.get('key',k['id']) != k:
                raise ValueError('Configuration readback failed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with transaction(os.environ['SUPPLY_DATABASE_URL'], readonly=not args.apply) as db:
        configure(db,args.apply)
    print('Verified' if args.apply else 'Dry run passed')
