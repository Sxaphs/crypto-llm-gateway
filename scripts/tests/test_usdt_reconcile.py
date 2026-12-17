import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace
from unittest.mock import patch

os.environ['PAYMENT_SKIP_DOTENV'] = '1'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reconcile
from lib import chain


class PaymentTests(unittest.TestCase):
    def test_routes(self):
        self.assertFalse(chain.contract_for('tron', 'usdc'))
        self.assertFalse(chain.contract_for('polygon', 'usdt'))
        self.assertFalse(chain.contract_for('bsc', 'usdc'))
        self.assertEqual(chain.contract_for('ethereum', 'usdc'), chain.ERC20_USDC_ETH)
        self.assertEqual(chain.contract_for('polygon', 'usdc', 'legacy'), 'legacy')
        self.assertEqual(chain.contract_for('ethereum', 'usdt'), chain.ERC20_USDT_ETH)

    @patch('lib.chain._http_get_json')
    def test_bsc_exact(self, get):
        item = dict(tokenDecimal='18', value='1000000000000000001', contractAddress=chain.BEP20_USDT_BSC)
        get.return_value = {'status': '1', 'result': [item]}
        cfg = SimpleNamespace(etherscan_api_key=token_hex())
        rows, error = reconcile.query_chain('addr', 'BSC', 'USDT', cfg, 0, 0)
        self.assertFalse(error)
        self.assertTrue('chainid=56' in get.call_args.args[0])
        self.assertEqual(rows[0]['chain'], 'bsc')
        self.assertEqual(rows[0]['amount'], Decimal('1.000000000000000001'))
        item['tokenDecimal'] = '6'
        self.assertIsNone(reconcile.query_chain('addr', 'bsc', 'usdt', cfg, 0, 0)[0])

    @patch('reconcile.query_chain')
    def test_wallet_inbound(self, query):
        query.return_value = ([dict(to='other', tx_hash='out'), dict(to='ADDR', tx_hash='in', amount=1)], '')
        wallets = [dict(network=n, address='addr') for n in ('bsc', 'ethereum')]
        orders = {'old': dict(network='ethereum', token='usdc', block_transaction_id='in')}
        issues = reconcile.wallet_inbound_check(wallets, orders, None, 0, 0, {'complete': True})
        self.assertEqual(len(issues), 2)
        self.assertEqual([c.args[2] for c in query.call_args_list], ['usdt', 'usdt'])
