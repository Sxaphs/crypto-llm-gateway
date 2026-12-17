"""Generate private price_plans by purpose (USD/MTok, global, 2026-12-15).
https://platform.claude.com/docs/en/about-claude/pricing
"""
import json
from decimal import Decimal as D


def rates():
    result = {}
    for purpose, discount in [('coding', D('0.60')), ('distill', D('0.80'))]:
        models = result[purpose] = {}
        for model, base, hit in [('claude-fable-5-2', 8, D('0.025')), ('claude-opus-5-5', 4, D('0.05'))]:
            plans = models[model] = {}
            for mode, factor in [('standard', 1), ('fast', 2), ('batch', D('0.5'))]:
                price = base * discount * factor
                fields = dict(input=1, output=5, write_5m=D('1.25'), write_1h=2, cache_read=hit)
                plans[mode] = {side: {k: float(price * v * markup) for k, v in fields.items()}
                               for side, markup in [('purchase', 1), ('sale', D('1.00'))]}
    return result


def public_rates():
    from decimal import ROUND_HALF_UP
    prices = rates()
    for models in prices.values():
        for plans in models.values():
            for mode, plan in plans.items():
                plans[mode] = {k: str(D(str(v)).quantize(D('0.01'), rounding=ROUND_HALF_UP))
                               for k, v in plan['sale'].items()}
    return prices


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--public', action='store_true', help='Display sale prices only, rounded to cents')
    print(json.dumps(public_rates() if parser.parse_args().public else rates(), indent=2))
