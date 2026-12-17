from decimal import Decimal

import httpx
import pytest
from app import bsc
from app.chain import BSC_USDT_CONTRACT
from app.clients import UpstreamError


@pytest.mark.parametrize('condition', ['ok','reorg','pending','duplicate','amount','wrong_chain','reverted'])
def test_verified_transfer(monkeypatch, condition):
    tx = '0x'+'9'*64
    payer, dest = '1'*40, '2'*40
    log = {'topics':[bsc.TRANSFER, '0x' + '0'*24+payer, '0x'+'0'*24+dest],
           'address':BSC_USDT_CONTRACT, 'data':f'0x{10**18:064x}'}
    receipt = dict(status='0x0' if condition=='reverted' else '0x1',transactionHash=tx,
                   blockNumber='0x10',blockHash='abc',logs=[log,log] if condition=='duplicate' else [log])
    answers = {'eth_chainId':'0x1' if condition=='wrong_chain' else '0x38', 'eth_getTransactionReceipt':receipt,
               'eth_getBlockByNumber':{'hash':'xyz' if condition=='reorg' else 'abc'},
               'eth_blockNumber':'0x11' if condition=='pending' else '0x12'}
    monkeypatch.setattr(bsc,'rpc',lambda client,method,*args: answers[method])
    args=(None,BSC_USDT_CONTRACT,'0x'+dest,tx,str(10**18+int(condition=='amount')))
    if condition=='ok':
        assert bsc.verify(*args)=='0x'+payer
    else:
        with pytest.raises(UpstreamError): bsc.verify(*args)


def test_quote_freshness(monkeypatch):
    import time
    row={'usd':0.998,'cny':6.7,'last_updated_at':int(time.time())}
    monkeypatch.setattr(bsc.httpx,'get',lambda *a,**kw: httpx.Response(200,json={'tether':row},request=httpx.Request('GET',bsc.PRICE)))
    rates=bsc.quote(300).rates
    assert abs(rates['usd']/rates['usdt']-Decimal('0.998'))<Decimal('1e-20')
    row['last_updated_at']-=400
    with pytest.raises(UpstreamError): bsc.quote(300)
