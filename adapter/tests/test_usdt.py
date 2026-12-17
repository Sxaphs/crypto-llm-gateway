from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine, text

from app.chain import ChainClient
from app.clients import UpstreamError
from app.signing import epay_md5, gmpay_hmac
from test_payments import callback_content, create_order, make_callback, submit_params


def test_binance_bsc_settlement(client, settings, epusdt, chain, notifier, monkeypatch):
    engine = create_engine(settings.new_api_database_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE top_ups SET payment_method='usdt.bsc'"))
    engine.dispose()
    create = epusdt.create_transaction
    monkeypatch.setattr(epusdt, 'create_transaction', lambda fields: dict(create(fields), network='binance'))
    params = dict(submit_params(False), type='usdt.bsc')
    params['sign'] = epay_md5(params, settings.epay_md5_key)
    assert client.post('/crypto-pay/submit.php', data=params, follow_redirects=False).status_code == 302
    assert epusdt.last_create_fields['network'] == 'binance'
    detail = epusdt.get_order
    monkeypatch.setattr(epusdt, 'get_order', lambda tid: dict(detail(tid), network='binance'))
    payload = dict(make_callback(), network='binance')
    payload.pop('signature')
    payload['signature'] = gmpay_hmac(payload, settings.gmpay_secret_key)
    for _ in range(2):
        assert client.post('/callbacks/gmpay', content=callback_content(payload)).status_code == 200
    assert chain.last_lookup[:2] == ('usdt', 'bsc')
    assert chain.calls == notifier.calls == epusdt.rate_calls == 1


@pytest.mark.parametrize('network', ['ethereum', 'polygon'])
def test_legacy_usdc_callback(client, settings, epusdt, chain, notifier, monkeypatch, network):
    create_order(client)
    engine = create_engine(settings.database_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE payment_orders SET token='usdc', network=:n, payment_type=:p"),
                     {'n': network, 'p': 'usdc.' + network})
    engine.dispose()
    detail = epusdt.get_order
    monkeypatch.setattr(epusdt, 'get_order', lambda tid: dict(detail(tid), token='USDC', network=network))
    epusdt.rates['usdc'] = Decimal('7')
    payload = dict(make_callback(), token='USDC')
    payload.pop('signature')
    payload['signature'] = gmpay_hmac(payload, settings.gmpay_secret_key)
    for _ in range(2):
        assert client.post('/callbacks/gmpay', content=callback_content(payload)).status_code == 200
    assert chain.last_lookup[:2] == ('usdc', network)
    assert chain.calls == notifier.calls == epusdt.rate_calls == 1


@pytest.mark.parametrize('method,allowed', [
    ('usdt.tron', True), ('usdt.bsc', True), ('usdt.ethereum', True),
    ('usdc.ethereum', False), ('usdc.polygon', False), ('usdt.polygon', False), ('usdc.bsc', False),
])
def test_submit_allowlist(client, settings, epusdt, method, allowed):
    engine = create_engine(settings.new_api_database_url)
    with engine.begin() as conn:
        conn.execute(text('UPDATE top_ups SET payment_method=:method'), {'method': method})
    engine.dispose()
    params = dict(submit_params(False), type=method)
    params['sign'] = epay_md5(params, settings.epay_md5_key)
    response = client.post('/crypto-pay/submit.php', data=params, follow_redirects=False)
    assert response.status_code == (302 if allowed else 400)
    assert epusdt.create_calls == int(allowed)
    if allowed:
        assert epusdt.last_create_fields['token'] == 'usdt'
        expected = 'binance' if method == 'usdt.bsc' else method.split('.')[1]
        assert epusdt.last_create_fields['network'] == expected


@pytest.mark.parametrize('network,cid,contract,scale', [
    ('bsc', '56', '0x55d398326f99059ff775485246999027b3197955', 18),
    ('ethereum', '1', '0xdac17f958d2ee523a2206206994597c13d831ec7', 6),
])
def test_evm_atomic_unit(settings, network, cid, contract, scale):
    row = dict(hash='tx', to='dest', value=str(10**scale + 1), contractAddress=contract,
               tokenDecimal=str(scale), confirmations='1')
    row['from'] = 'payer'
    def handler(req):
        assert req.url.params['chainid'] == cid
        assert req.url.params['contractaddress'].lower() == contract
        return httpx.Response(200, json={'status': '1', 'result': [row]})
    chain = ChainClient(settings, httpx.MockTransport(handler))
    args = ('usdt', network, 'dest', 'tx')
    amount = Decimal(1) + Decimal(f'1e-{scale}')
    assert chain.get_payer(*args, amount) == 'payer'
    with pytest.raises(UpstreamError):
        chain.get_payer(*args, Decimal('1.00000000000000000000000000000001'))
    row['tokenDecimal'] = '8'
    with pytest.raises(UpstreamError):
        chain.get_payer(*args, amount)
    chain.close()
