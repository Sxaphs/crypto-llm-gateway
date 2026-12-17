"""Local BEP20 checkout: independently verify a receipt and timestamped USD price."""
import re
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from .clients import RateQuote, UpstreamError, _json_response

RPC = 'https://bsc-rpc.publicnode.com'
PRICE = 'https://api.coingecko.com/api/v3/simple/price'
TRANSFER = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'


def rpc(client, method, *args):
    try:
        response = client.post(RPC, json={'id': 1, 'jsonrpc': '2.0', 'method': method, 'params': list(args)})
        response.raise_for_status()
        return _json_response(response)['result']
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise UpstreamError('BSC RPC unavailable') from exc


def verify(client, contract, address, tx, amount):
    tx, address = tx.lower(), address.lower()
    if not re.fullmatch('0x[0-9a-f]{64}', tx) or not re.fullmatch('0x[0-9a-f]{40}', address):
        raise UpstreamError('Invalid BSC transaction or address')
    if rpc(client, 'eth_chainId') != '0x38':
        raise UpstreamError('Incorrect BSC network')
    receipt = rpc(client, 'eth_getTransactionReceipt', tx)
    if not receipt or receipt.get('transactionHash') != tx or receipt.get('status') != '0x1':
        raise UpstreamError('Transaction not confirmed')
    height = receipt['blockNumber']
    block = rpc(client, 'eth_getBlockByNumber', height, False)
    if not block or not block.get('hash') or block['hash'] != receipt.get('blockHash') or int(rpc(client, 'eth_blockNumber'), 16) - int(height, 16) < 2:
        raise UpstreamError('BSC confirmation pending')
    matches = []
    for log in receipt.get('logs', []):
        topics = log.get('topics', [])
        if (log.get('removed') or log.get('address','').lower() != contract.lower() or len(topics) != 3
                or topics[0] != TRANSFER or topics[2] != '0x' + '0'*24 + address[2:]
                or not re.fullmatch('0x0{24}[0-9a-f]{40}', topics[1])
                or log.get('data') != f'0x{int(amount):064x}'):
            continue
        matches.append('0x'+topics[1][-40:])
    if len(matches) != 1:
        raise UpstreamError('Expected one matching transfer')
    return matches[0]


def quote(max_age):
    try:
        response = httpx.get(PRICE, params={'ids':'tether','vs_currencies':'cny,usd','include_last_updated_at':'true'}, timeout=10)
        response.raise_for_status()
        data = _json_response(response)['tether']
        usd, cny = Decimal(str(data['usd'])), Decimal(str(data['cny']))
        observed = datetime.fromtimestamp(int(data['last_updated_at']), timezone.utc)
        if not (usd.is_finite() and cny.is_finite() and usd > 0 and cny > 0 and -30 <= (datetime.now(timezone.utc)-observed).total_seconds() <= max_age):
            raise ValueError
        return RateQuote({'usdt': Decimal(1)/cny, 'usd': usd/cny, 'usd_per_usdt': usd},
                         PRICE+'?ids=tether&vs_currencies=cny,usd&include_last_updated_at=true', observed)
    except (httpx.HTTPError, KeyError, ArithmeticError, ValueError, TypeError, OverflowError) as exc:
        raise UpstreamError('USDT quote unavailable or stale') from exc
