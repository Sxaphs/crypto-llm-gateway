"""Private supplier quote, USD per million tokens. No markup or implicit permission for Batch."""
import json
from decimal import Decimal as D

GROUPS = {'Provider-A': 100, 'Provider-B': 80, 'Provider-C': 90, 'Provider-D': 60}
BASE = {'fable-5':10,'fable-5-1':10,'fable-5-2':8,'haiku-4-5':1,'haiku-4-5-20251001':1,
        'haiku-5-5':D('0.10'),'opus-4-5':5,'opus-4-5-20251101':5,'opus-4-6':5,'opus-4-7':5,
        'opus-4-8':5,'opus-5':5,'opus-5-5':4,'sonnet-4-6':3,'sonnet-5':2,'sonnet-5-5':2}
SHORT = 'haiku-5-5 opus-4-7 opus-4-8 opus-5 opus-5-5 sonnet-4-6 sonnet-5 sonnet-5-5'.split()
FAST = {'opus-5', 'opus-5-5', 'fable-5-2'}


def quote(group, model, long=False):
    base = D(BASE[model])
    if long and model == 'haiku-5-5':
        base = D('0.50')
    read = D('0.025') if model in ('fable-5-1','fable-5-2') else D('0.05') if model in ('opus-5-5','sonnet-5-5') else D('0.1')
    modes = {'standard':1,'batch':D('0.5')}
    if model in FAST:
        modes['fast'] = 2
    result = {}
    for mode, factor in modes.items():
        unit = base * GROUPS[group] / 100 * factor
        prices = dict(input=unit, output=unit*5, write_5m=unit*D('1.25'), write_1h=unit*2, cache_read=unit*read)
        result[mode] = {'purchase': {k: float(v) for k, v in prices.items()},
                        'sale': {k: float(v.quantize(D('0.01'), rounding='ROUND_CEILING')) for k, v in prices.items()}}
    return result


def catalog():
    result = {}
    for group, percent in GROUPS.items():
        names = {'Provider-A':SHORT+['haiku-4-5','fable-5','fable-5-1','fable-5-2','haiku-4-5-20251001','opus-4-6'],'Provider-D':SHORT+['opus-4-6']}.get(group,BASE)
        result[group] = dict(percent=percent, test_allowance_usd=30, price_plans={'claude-'+m:quote(group,m) for m in names},
                             over_100000_prompt_tokens={'claude-haiku-5-5':quote(group,'haiku-5-5',True)})
    return result


if __name__ == '__main__':
    print(json.dumps(catalog(),ensure_ascii=False,indent=2))
