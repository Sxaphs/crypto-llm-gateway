from copy import deepcopy
from scripts.configure_vendor_trials import configure, LABELS
from scripts.vendor_claude_rates import catalog
from manager.domain import deployments


def test_vendor_profiles():
    class Store:
        def all(self, kind):
            return deepcopy(list(self.rows.values()))

        def get(self, kind, ident):
            return self.rows[ident] if kind == 'key' else dict(enabled=True,api_format='anthropic')

        def save(self, kind, record):
            self.rows[record['id']] = record

        def audit(self, action, ident):
            self.events.append(ident)

    store = Store()
    store.rows = {}
    store.events = []
    for name, item in catalog().items():
        zl = name == 'Provider-C'
        store.rows[name] = dict(id=name, name=name, supplier_id='test', tier='official', allow_batch=zl,
            purpose='distill' if zl else 'coding', models=list(item['price_plans']), enabled=True)
    configure(store)
    assert not store.events
    configure(store, True)
    configure(store, True)
    assert len(store.events) == 4
    assert sum(len(k['price_plans']) for k in store.rows.values()) == 55
    for name, k in store.rows.items():
        assert k['resource'] == LABELS[name] and k['balance'] == 30
        assert k['max_parallel'] == (8 if k['allow_batch'] else 1)
        for plan in k['price_plans'].values():
            from decimal import Decimal
            for pair in plan.values():
                for field, value in pair['purchase'].items():
                    assert Decimal(str(pair['sale'][field])) == Decimal(str(value)).quantize(Decimal('0.01'), rounding='ROUND_CEILING')
    from manager.billing import expressions
    rows = [dict(k, model=m) for k in store.rows.values() for m in k['models']]
    prices = expressions(rows)
    assert len(prices) == 55
    for pool, rate in [('coding-alpha','4'), ('coding-beta','3.2'), ('coding-delta','2.4'), ('distill-gamma','2.7')]:
        assert f'tier("standard", p * {rate} +' in prices[pool+'/claude-opus-5-5']
    assert 'len > 100000' in prices['coding-alpha/claude-haiku-5-5']
    from managed_runtime.meter import price
    item = dict(store.rows['Provider-A'], encrypted_key='mock')
    node = next(r for r in deployments(item, dict(base_url='https://example.invalid',api_format='anthropic'), {}) if r['model']=='claude-haiku-5-5')
    snap = dict(node['price_plans'][node['model']]['standard'], long_rates=node['long_rates'])
    for count, rate in [(100000,100),(100001,500)]:
        assert price(snap,dict(input=count,output=0,cache_read=0,write_5m=0,write_1h=0))['sale_nano']==count*rate
    assert store.rows['Provider-C']['tpm'] == 20000000
    old = dict(id='old', models=['legacy'], encrypted_key='mock')
    assert next(deployments(old,dict(base_url='https://example.invalid',api_format='anthropic'),{}))['model']=='legacy'
