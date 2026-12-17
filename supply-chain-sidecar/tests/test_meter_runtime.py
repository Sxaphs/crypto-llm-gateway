import json

import pytest
from aiohttp import web

from managed_runtime import group, messages, meter
from managed_runtime.__main__ import prepare, usage
from managed_runtime.ledger import Ledger


def deployment():
    purchase = dict(input=1, output=2, write_5m=3, write_1h=4, cache_read=.1)
    fast = dict(purchase=purchase, sale=dict.fromkeys(purchase, 10))
    standard = dict(purchase=dict.fromkeys(purchase, 1), sale=dict.fromkeys(purchase, 2))
    return dict(id='a', key_id='k', purpose='distill', tier='vip', model='m', allow_batch=True,
                price_plans={'m': dict(fast=fast, standard=standard, batch=standard)},
                input_price=7, output_price=8, rpm=10, tpm=10000, max_parallel=1,
                daily_budget=None, balance=.00005, expires_at=None)


@pytest.fixture
def ledger():
    book = Ledger(':memory:')
    yield book
    book.db.close()


def reserve(ledger, row, mode='fast'):
    return ledger.reserve([row], group(row), set(), None, 10, 5, 100, mode=mode)


def details(ledger):
    return json.loads(ledger.db.execute('SELECT details FROM meter').fetchone()[0])


def test_snapshot(ledger):
    row = deployment()
    assert reserve(ledger, dict(row, balance=.000049)) is None
    ticket = reserve(ledger, row)
    assert details(ledger)['purchase_nano'] == 50000
    row['price_plans']['m']['fast']['purchase']['input'] = 999
    actual = messages.usage(dict(input_tokens=2, output_tokens=3, cache_read_input_tokens=4,
        cache_creation_input_tokens=3, cache_creation=dict(ephemeral_1h_input_tokens=2, ephemeral_5m_input_tokens=1)))
    ledger.finish(*ticket, actual, 'ok', 101)
    d = details(ledger)
    assert d['counts'] == dict(input=2, output=3, write_5m=1, write_1h=2, cache_read=4)
    assert d['mode'] == 'fast' and not d['estimated']
    assert (d['purchase_nano'], d['sale_nano'], d['profit_nano']) == (19400, 120000, 100600)
    assert ledger.db.execute('SELECT prompt,completion,nano_usd FROM usage').fetchone() == (9, 3, 19400)


def test_modes(ledger):
    row = deployment()
    assert reserve(ledger, row, 'batch') is None
    assert reserve(ledger, dict(row, model='m-2')) is None
    assert meter.plans(dict(row, model='m-2'))['standard']['purchase']['input'] == 7
    assert meter.request_mode({'speed': 'fast'}) == meter.request_mode({'service_tier': 'priority'}) == 'fast'
    ticket = reserve(ledger, row, 'standard')
    ledger.finish(*ticket, None, 'failed', 101)
    assert details(ledger)['estimated'] and details(ledger)['purchase_nano'] == 15000
    assert details(ledger)['sale_nano'] == sum(details(ledger)['counts'].values()) == 0
    for check in (prepare, messages.prepare):
        for field in ('speed', 'service_tier', 'mode'):
            with pytest.raises(web.HTTPBadRequest):
                check(dict(model='m', messages=[{}], max_tokens=2, **{field: 'batch'}))


def test_cache_usage():
    info = dict(prompt_tokens=10, completion_tokens=2, prompt_tokens_details=dict(cached_tokens=6))
    assert usage({'usage': info}) == dict(input=4, output=2, write_5m=0, write_1h=0, cache_read=6)
    assert usage({'usage': dict(info, prompt_tokens=5)}) is None
    assert messages.usage(dict(input_tokens=1, output_tokens=True)) is None
    assert messages.usage(dict(input_tokens=1, output_tokens=2, cache_creation_input_tokens=7))['write_5m'] == 7


@pytest.mark.parametrize('bad', [False, -1, '1', float('inf')])
def test_rates(bad):
    row = deployment()
    row['price_plans']['m']['fast']['sale']['cache_read'] = bad
    with pytest.raises(ValueError):
        meter.validate(row)
