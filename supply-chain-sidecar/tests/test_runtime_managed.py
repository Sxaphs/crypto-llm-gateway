import base64
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

from managed_runtime import group, inventory, private, render
from managed_runtime.__main__ import Generation, Supervisor, prepare
from managed_runtime.ledger import Ledger, affinity

MASTER = 'ab' * 32


def node(i='a', **changes):
    nonce = b'1' * 12
    encrypted = AESGCM(bytes.fromhex(MASTER)).encrypt(nonce, b'fake-secret', None)
    row = dict(id=i, key_id='key-' + i, api_base='https://example.invalid', api_format='openai',
               model='m', upstream_model='m', api_key_env='KEY_' + i, purpose='coding', tier='vip',
               encrypted_key=base64.b64encode(nonce + encrypted).decode(), max_parallel=1, rpm=10,
               tpm=10000, expires_at=None, daily_budget=1, balance=None, input_price=1, output_price=2,
               allow_probe=False, allow_batch=True)
    row.update(changes)
    return row


class Contract(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(':memory:')
        self.addCleanup(self.db.db.close)

    def reserve(self, rows, now=100, session=None):
        return self.db.reserve(rows, group(rows[0]), set(), session, 10, 20, now)

    def test_render_and_authentication(self):
        rows = inventory(json.dumps([node(api_format='anthropic', model='claude-fable-5-2')]))
        config, env = render(rows, MASTER)
        self.assertEqual(list(env.values()), ['fake-secret'])
        self.assertNotIn('fake-secret', repr(config))
        self.assertEqual(config['model_list'][0]['litellm_params']['model'], 'anthropic/m')
        self.assertEqual(config['router_settings']['fallbacks'], [])
        with self.assertRaises(InvalidTag):
            render(rows, '00' * 32)

    def test_invalid_inventory(self):
        for rows in ([node(), node()], [node(upstream_model='Claude-Fable-5.2')],
                     [node(model='Fable_5_2')], [node(api_base='https://example.invalid/path')],
                     [node(tier='lab')], [node(), node('b', api_key_env='KEY_a')]):
            with self.assertRaises(ValueError):
                inventory(json.dumps(rows))

    def test_disallow_route_overrides(self):
        for field in ['api_key', 'api_base', 'fallbacks', 'metadata', 'n', 'extra_body']:
            with self.assertRaises(web.HTTPBadRequest):
                prepare({'messages': [{}], 'model': 'coding-vip/m', field: 'x'})

    def test_shared_parallel_rpm(self):
        a, b = node(rpm=1), node('b', model='other', key_id='key-a', rpm=1)
        ticket = self.reserve([a])
        self.assertIsNone(self.reserve([b]))
        self.db.finish(*ticket, (2, 3), 'ok', 101)
        self.assertIsNone(self.reserve([b]))
        self.assertIsNotNone(self.reserve([b], 160))

    def test_quota_and_day(self):
        for r in [node(tpm=29), node(expires_at=100), node(balance=0.000049), node(daily_budget=0)]:
            self.assertIsNone(self.reserve([r]))
        a = node(daily_budget=0.00005)
        self.db.finish(*self.reserve([a]), (2, 3), 'ok', 100)
        self.assertEqual(self.db.db.execute('SELECT nano_usd FROM usage').fetchone(), (8000,))
        self.assertIsNone(self.reserve([a], 86399))
        self.assertIsNotNone(self.reserve([a], 86400))

    def test_balance_and_cooldown(self):
        a, b = node(), node('b')
        self.db.finish(*self.reserve([a, b]), None, 'failed', 100)
        self.assertEqual(self.reserve([a, b])[0], b)
        for _ in range(2):
            self.db.finish(*self.reserve([a]), None, 'failed', 100)
        self.assertIsNone(self.reserve([a], 219))
        self.assertIsNotNone(self.reserve([a], 220))

    def test_affinity(self):
        headers = {'X-Supply-User': 'u', 'X-Supply-Session': 's'}
        self.assertIsNone(affinity(headers, 'test'))
        headers['X-Supply-Signature'] = hmac.digest(b'test', b'["u","s"]', 'sha256').hex()
        session = affinity(headers, 'test')
        self.assertTrue(session)
        self.assertIsNone(affinity(dict(headers, **{'X-Supply-User': 'v'}), 'test'))
        rows = [node(), node('b')]
        ticket = self.reserve(rows, session=session)
        self.db.finish(*ticket, (1, 1), 'ok', 100)
        self.assertEqual(ticket[0], self.reserve(rows, session=session)[0])


class Forward(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.s = Supervisor(Path(tmp.name), 'test', MASTER)
        self.addCleanup(self.s.ledger.db.close)
        rows = [node(), node('b'), node('c', purpose='distill'), node('d', tier='official'),
                node('e', purpose='lab', tier='lab'), node('f', purpose='distill', tier='official')]
        raw = json.dumps(rows).encode()
        self.s.source.write_bytes(raw)
        self.s.active = Generation(raw, rows, 'mock', SimpleNamespace(returncode=None), None)
        self.s.client = MagicMock()
        self.req = SimpleNamespace(headers=self.s.auth, path='/v1/chat/completions',
                                   json=AsyncMock(return_value={'model': 'coding-vip/m', 'messages': [{}]}))

    async def test_exhaust_same_group_only(self):
        self.s.client.post.return_value.__aenter__.return_value.status = 503
        with self.assertRaises(web.HTTPBadGateway):
            await self.s.forward(self.req)
        self.assertEqual([call.kwargs['json']['model'] for call in self.s.client.post.call_args_list],
                         [private(node()), private(node('b'))])

    async def test_dynamic_quarantine_and_reload(self):
        q = self.s.state / 'quarantine.json'
        q.write_text('{"a":"quality", "key-b":"paused"}')
        with self.assertRaises(web.HTTPTooManyRequests):
            await self.s.forward(self.req)
        q.write_text('{}')
        upstream = self.s.client.post.return_value.__aenter__.return_value
        upstream.status = 200
        upstream.json.return_value = {'usage': {'prompt_tokens': 7, 'completion_tokens': 4}}
        result = await self.s.forward(self.req)
        self.assertEqual(json.loads(result.body)['model'], 'coding-vip/m')
        self.assertEqual(self.s.ledger.db.execute('SELECT prompt,completion FROM usage').fetchone(), (7, 4))
        self.s.source.write_bytes(b'[]')
        with self.assertRaises(web.HTTPServiceUnavailable):
            await self.s.forward(self.req)

    async def test_stage_workers(self):
        self.s.directory = self.s.state
        rows = [node()]
        raw = json.dumps(rows).encode()
        self.s.source.write_bytes(raw)
        models = self.s.client.get.return_value.__aenter__.return_value
        models.status = 200
        models.json.return_value = {'data': [{'id': private(rows[0])}]}
        with patch('managed_runtime.__main__.socket.socket') as sock, \
                patch('managed_runtime.__main__.os.environ', {}), \
                patch('managed_runtime.__main__.asyncio.create_subprocess_exec') as launch:
            sock.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 9999)
            launch.return_value.returncode = None
            await self.s.stage(raw, rows)
        self.assertEqual(self.s.active.raw, raw)
        args = launch.call_args.args
        self.assertEqual(args[args.index('--num_workers') + 1], '2')
        self.assertNotIn('SUPPLY_ENCRYPTION_KEY', launch.call_args.kwargs['env'])
        self.assertNotIn(b'fake-secret', self.s.active.config.read_bytes())

    async def test_stream_never_replayed(self):
        self.req.json.return_value['stream'] = True
        upstream = self.s.client.post.return_value.__aenter__.return_value
        upstream.status = 200
        upstream.content.__aiter__.return_value = [b'data: {"choices":[]}', b'data: {"error":"bad"}']
        with patch('managed_runtime.__main__.web.StreamResponse') as response:
            response.return_value.prepare = AsyncMock()
            response.return_value.write = AsyncMock()
            await self.s.forward(self.req)
            response.return_value.force_close.assert_called_once()
        self.s.client.post.assert_called_once()
        self.assertFalse(self.s.active.requests)
