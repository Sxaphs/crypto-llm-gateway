"""Translate published Claude prices to New API token expressions."""
from decimal import Decimal

FIELDS = dict(input='p', output='c', write_5m='cc', write_1h='cc1h', cache_read='cr')
MODELS = {'claude-fable-5-2', 'claude-opus-5-5'}


def expressions(rows):
    result = {}
    for row in rows:
        name = row['model']
        vendor = row.get('resource')
        if not vendor and (name not in MODELS or row['tier'] != 'official' or row['purpose'] not in ('coding', 'distill')):
            continue
        plan = row.get('price_plans', {}).get(name)
        if vendor:
            from managed_runtime import group
            from scripts.configure_vendor_trials import LABELS
            from scripts.vendor_claude_rates import quote
            source = next((s for s, label in LABELS.items() if label == vendor), None)
            base = name.removeprefix('claude-')
            if not source or not name.startswith('claude-') or plan != quote(source, base):
                raise ValueError('Vendor price mismatch')
            name = group(row)
        if not plan:
            continue
        parts = {}
        modes = {mode: plan[mode] for mode in ('standard', 'fast') if mode in plan}
        if vendor and base == 'haiku-5-5':
            modes['long'] = quote(source, base, True)['standard']
        for mode, item in modes.items():
            prices = item['sale']
            terms = []
            for field, var in FIELDS.items():
                rate = Decimal(str(prices[field]))
                if row['purpose'] == 'distill':
                    rate *= Decimal('0.75')
                if not rate.is_finite() or rate <= 0:
                    raise ValueError('Invalid sale rate')
                terms.append(f'{var} * {rate.normalize():f}')
            parts[mode] = ' + '.join(terms)
        expr = f'tier("standard", {parts["standard"]})'
        if 'fast' in parts:
            expr = ('(param("speed") == "fast" || param("service_tier") == "fast" || param("service_tier") == "priority")'
                    f' ? tier("fast", {parts["fast"]}) : {expr}')
        if 'long' in parts:
            expr = f'len > 100000 ? tier("long", {parts["long"]}) : {expr}'
        if result.setdefault(name, expr) != expr:
            raise ValueError('Conflicting sale rates for shared model')
    return result
