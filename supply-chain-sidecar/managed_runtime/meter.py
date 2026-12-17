"""Normalize provider counters and price a single synchronous attempt."""
import math
from decimal import Decimal, ROUND_CEILING

from aiohttp import web

FIELDS = ('input', 'output', 'write_5m', 'write_1h', 'cache_read')
MAX_SQL = 2**63 - 1


def request_mode(data):
    speed = data.get('speed', 'standard')
    tier = data.get('service_tier', 'auto')
    if speed not in ('standard', 'fast') or tier not in ('auto', 'standard', 'standard_only', 'default', 'priority', 'fast'):
        raise web.HTTPBadRequest(text='Unsupported synchronous service mode')
    return 'fast' if speed == 'fast' or tier in ('fast', 'priority') else 'standard'


def plans(row):
    mapping = row.get('price_plans', {})
    if not isinstance(mapping, dict):
        raise ValueError('invalid price plans')
    if row['model'] in mapping:
        return mapping[row['model']]
    rates = dict.fromkeys(FIELDS, row['input_price'])
    rates['output'] = row['output_price']
    return {'standard': {'purchase': rates, 'sale': dict.fromkeys(FIELDS, 0)}}


def validate(row):
    plan = plans(row)
    if not isinstance(plan, dict) or 'standard' not in plan or plan.keys() - {'standard', 'fast', 'batch'}:
        raise ValueError('invalid model price plan')
    for pair in plan.values():
        if not isinstance(pair, dict) or pair.keys() != {'purchase', 'sale'}:
            raise ValueError('invalid price pair')
        for rates in pair.values():
            if not isinstance(rates, dict) or rates.keys() != set(FIELDS) or any(
                    type(v) not in (int, float) or v < 0 or v > MAX_SQL or not math.isfinite(v)
                    for v in rates.values()):
                raise ValueError('invalid rates')


def counts(info, *, chat=False):
    if not isinstance(info, dict):
        return None
    details = info.get('prompt_tokens_details') if chat else None
    if details is None:
        details = {}
    if not isinstance(details, dict):
        return None
    prompt = info.get('prompt_tokens' if chat else 'input_tokens')
    output = info.get('completion_tokens' if chat else 'output_tokens')
    read = details.get('cached_tokens', info.get('cache_read_input_tokens', 0))
    creation = info.get('cache_creation', details.get('cache_creation'))
    if creation is None:
        creation = {}
    if not isinstance(creation, dict):
        return None
    hour = creation.get('ephemeral_1h_input_tokens', details.get('cache_creation_input_tokens_1h', 0))
    short = creation.get('ephemeral_5m_input_tokens', details.get('cache_creation_input_tokens_5m', 0))
    total = info.get('cache_creation_input_tokens', details.get('cache_creation_tokens', details.get('cache_creation_input_tokens', 0)))
    if not all(type(n) is int and 0 <= n <= MAX_SQL for n in (prompt, output, read, short, hour, total)):
        return None
    # Aggregate-only cache writes use the provider's default TTL (5 minutes).
    if total and short + hour > total:
        return None
    short = max(short, total - hour)
    # OpenAI prompt_tokens includes cache traffic; native Messages input_tokens does not.
    if chat:
        prompt -= read + short + hour
    if prompt < 0 or prompt + read + short + hour + output > MAX_SQL:
        return None
    return dict(input=prompt, output=output, write_5m=short, write_1h=hour, cache_read=read)


def nano(rates, tokens, reserve=False):
    if reserve:
        # Before dispatch every prompt token could fall into the costliest input class.
        rate = max(v for k, v in rates.items() if k != 'output')
        rates = dict(rates, input=rate)
    amount = sum(Decimal(str(rates[k])) * tokens[k] for k in FIELDS)
    return int((amount * 1000).to_integral_value(rounding=ROUND_CEILING))


def price(snapshot, tokens, reserve=False):
    if snapshot.get('long_rates') and sum(tokens[k] for k in FIELDS if k != 'output') > 100000:
        snapshot = dict(snapshot, **snapshot['long_rates'])
    purchase = nano(snapshot['purchase'], tokens, reserve)
    # Never report a request limit as observed traffic or earned sales.
    sale = 0 if reserve else nano(snapshot['sale'], tokens)
    observed = dict.fromkeys(FIELDS, 0) if reserve else tokens
    return dict(snapshot, counts=observed, purchase_nano=purchase, sale_nano=sale,
                profit_nano=sale - purchase, estimated=reserve)
