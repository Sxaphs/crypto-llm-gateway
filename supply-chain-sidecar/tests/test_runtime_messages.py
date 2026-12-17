import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import yaml
from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from managed_runtime import inventory, private
from managed_runtime.__main__ import Supervisor

MASTER = 'ab' * 32
MODEL = 'claude-fable-5-2'
PUBLIC = 'coding-official/' + MODEL


def publish(directory, enabled=True):
    from manager import app as api
    state = SimpleNamespace(directory=directory, url='mock', cipher=AESGCM(bytes.fromhex(MASTER)))
    with patch.object(api.app, 'state', state), patch.object(api, 'transaction') as tx:
        db = tx.return_value.__enter__.return_value
        records = {}
        db.save.side_effect = lambda kind, record: records.update({kind: [record]})
        db.all.side_effect = records.get
        supplier = api.add_supplier(api.Supplier(name='mock', base_url='https://example.invalid/v1', api_format='anthropic'))
        api.add_key(api.Credential(name='mock', supplier_id=supplier['id'], purpose='coding', tier='official',
                                   models=[MODEL], api_key='mock-upstream', enabled=enabled))
        return api.publish()['published']


class Messages(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        try:
            from manager import app as api
        except ModuleNotFoundError as exc:
            if exc.name not in ('fastapi', 'psycopg'):
                raise
            self.skipTest('Requires manager dependencies')
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.s = Supervisor(Path(tmp.name) / 'state', 'mock-master', MASTER)
        self.addCleanup(self.s.ledger.db.close)
        self.s.directory = self.s.state
        self.s.client = MagicMock()
        self.assertEqual(publish(self.s.state), 1)
        self.raw = self.s.source.read_bytes()
        self.rows = inventory(self.raw)
        self.alias = private(self.rows[0])
        self.ready = self.s.client.get.return_value.__aenter__.return_value
        self.ready.status = 200
        self.ready.json.return_value = {'data': [{'id': self.alias}]}
        self.req = SimpleNamespace(path='/v1/messages', headers={'x-api-key': 'mock-master',
            'anthropic-version': '2023-06-01', 'anthropic-beta': 'mock'}, json=AsyncMock(return_value={
            'model': PUBLIC, 'max_tokens': 100, 'messages': [{'role': 'user', 'content': 'hi'}],
            'system': [{'type': 'text', 'text': 'hello', 'cache_control': {'type': 'ephemeral'}}],
            'tools': [{'name': 'demo', 'input_schema': {'type': 'object'}}]}))
        self.up = self.s.client.post.return_value.__aenter__.return_value
        self.up.status = 200

    async def stage(self):
        with patch('managed_runtime.__main__.socket.socket') as sock, patch('managed_runtime.__main__.os.environ', {}), \
                patch('managed_runtime.__main__.asyncio.create_subprocess_exec') as launch:
            sock.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
            launch.return_value.returncode = None
            await self.s.stage(self.raw, self.rows)
            return launch.call_args.kwargs['env']

    async def test_publish_decrypt_route(self):
        env = await self.stage()
        config = self.s.active.config.read_bytes()
        params = yaml.safe_load(config)['model_list'][0]['litellm_params']
        self.assertNotIn(b'mock-upstream', config + self.raw)
        self.assertEqual(env[params['api_key'].removeprefix('os.environ/')], 'mock-upstream')
        self.assertEqual(params['model'], 'anthropic/' + MODEL)
        self.assertEqual(params['api_base'], 'https://example.invalid')
        self.up.json.return_value = {'model': self.alias, 'type': 'message', 'usage': {'input_tokens': 5, 'output_tokens': 3}}
        result = await self.s.forward(self.req)
        self.assertEqual(json.loads(result.body)['model'], PUBLIC)
        call = self.s.client.post.call_args
        self.assertTrue(call.args[0].endswith('/v1/messages'))
        self.assertEqual(call.kwargs['json'], dict(self.req.json.return_value, model=self.alias))
        self.assertEqual(call.kwargs['headers']['anthropic-beta'], 'mock')
        self.assertNotIn('x-api-key', call.kwargs['headers'])
        self.assertEqual(publish(self.s.state, False), 0)
        with self.assertRaises(web.HTTPServiceUnavailable):
            self.s.current()

    async def test_replaced_while_starting(self):
        async def replace():
            publish(self.s.state, False)
            return {'data': [{'id': self.alias}]}
        self.ready.json.side_effect = replace
        await self.stage()
        self.assertIsNone(self.s.active)
        response = await self.s.forward(SimpleNamespace(path='/health/liveliness'))
        self.assertEqual(response.status, 200)

    async def test_stream(self):
        await self.stage()
        self.req.json.return_value['stream'] = True
        events = [{'type': 'message_start', 'message': {'model': self.alias, 'usage': {'input_tokens': 2,
                   'cache_read_input_tokens': 8, 'cache_creation_input_tokens': 7, 'output_tokens': 1}}},
                  {'type': 'content_block_delta', 'delta': {'type': 'input_json_delta', 'partial_json': '{}'}},
                  {'type': 'message_delta', 'usage': {'output_tokens': 6}}, {'type': 'message_stop'}]
        self.up.content.__aiter__.return_value = [line for e in events for line in
            (f"event: {e['type']}\n".encode(), b'data: ' + json.dumps(e).encode() + b'\n', b'\n')]
        with patch('managed_runtime.__main__.web.StreamResponse') as response:
            out = response.return_value
            out.write = AsyncMock()
            out.prepare = AsyncMock()
            out.write_eof = AsyncMock()
            await self.s.forward(self.req)
            wire = b''.join(c.args[0] for c in out.write.call_args_list)
            self.assertIn(b'event: message_stop', wire)
            self.assertIn(b'input_json_delta', wire)
            self.assertNotIn(self.alias.encode(), wire)
            self.assertIn(PUBLIC.encode(), wire)
            self.assertNotIn('stream_options', self.s.client.post.call_args.kwargs['json'])
            self.assertEqual(self.s.ledger.db.execute('SELECT prompt, completion FROM usage').fetchone(), (17, 6))
