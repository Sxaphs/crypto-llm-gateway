from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text

from app import bsc
from app.clients import RateQuote, UpstreamError
from app.db import Database
from app.main import create_app
from app.models import PaymentOrder
from app.signing import gmpay_hmac
from test_payments import callback_content, create_order, make_callback, submit_params


@pytest.fixture
def checkout(settings, new_api_row, epusdt, chain, notifier):
    engine = create_engine(settings.new_api_database_url)
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE top_ups ADD COLUMN amount INTEGER DEFAULT 100'))
    engine.dispose()
    with TestClient(create_app(settings=replace(settings, coingecko_usd_checkout=True),
            epusdt_client=epusdt, chain_client=chain, notifier=notifier)) as client:
        yield client


def test_two_observations_and_duplicate(checkout, settings, epusdt, monkeypatch, notifier):
    now = datetime.now(timezone.utc)
    prices = iter(['0.98', '0.99'])
    def quote(age):
        return RateQuote(dict(usd_per_usdt=Decimal(next(prices)), usd=Decimal('.15'),
                              usdt=Decimal('.151')), bsc.PRICE, now)
    monkeypatch.setattr(bsc, 'quote', quote)
    create = epusdt.create_transaction
    detail = epusdt.get_order
    requested, actual = Decimal('102.04'), Decimal('102.05')
    monkeypatch.setattr(epusdt, 'create_transaction', lambda f: dict(create(f), currency='USDT', actual_amount=actual))
    monkeypatch.setattr(epusdt, 'get_order', lambda t: dict(detail(t), currency='USDT', amount=requested,
                        actual_amount=actual, updated_at=now.isoformat()))
    create_order(checkout)
    create_order(checkout)
    assert epusdt.create_calls == 1
    assert epusdt.last_create_fields['amount'] == requested
    assert epusdt.last_create_fields['currency'] == 'usdt'
    payload = dict(make_callback(), amount='102.04', actual_amount='102.05')
    payload.pop('signature')
    payload['signature'] = gmpay_hmac(payload, settings.gmpay_secret_key)
    for _ in range(2):
        assert checkout.post('/callbacks/gmpay', content=callback_content(payload)).status_code == 200
    assert notifier.calls == 1 and not epusdt.rate_calls
    with Database(settings.database_url).session() as db:
        order = db.query(PaymentOrder).one()
        assert order.checkout.usd_per_token == Decimal('0.98')
        assert order.usd_per_token == Decimal('0.99')
        assert order.settled_usd == Decimal('101.0295')


def test_refuse_missing_quote( checkout, epusdt, monkeypatch):
    def unavailable(age):
        raise UpstreamError('stale')
    monkeypatch.setattr(bsc, 'quote', unavailable)
    assert checkout.post('/crypto-pay/submit.php', data=submit_params()).status_code == 502
    assert not epusdt.create_calls
