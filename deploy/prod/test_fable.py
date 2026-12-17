"""Run with python -B test_fable.py -v; all test output stays under prod."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'supply-chain-sidecar')]
import fable
from controller import quarantine, release

ENV = {'FABLE_API_BASE': 'https://vendor.invalid:8443', 'FABLE_API_KEY': 'dummy-only-key'}


class FableTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.inventory = self.state / 'inventory.json'
        self.config = self.root / 'litellm/config.yaml'
        fable.sync(self.root, ENV)

    def test_contract(self):
        row, = json.loads(self.inventory.read_bytes())
        self.assertEqual(row['api_base'], ENV['FABLE_API_BASE'])
        self.assertEqual(row['api_format'], 'anthropic')
        self.assertEqual(row['api_key_env'], 'FABLE_API_KEY')
        config = yaml.safe_load(self.config.read_bytes())
        model, = config['model_list']
        self.assertEqual(model['model_name'], 'tier-vip/claude-fable-5-2')
        self.assertEqual(model['model_info']['id'], row['id'])
        params = model['litellm_params']
        self.assertEqual(params['model'], 'anthropic/claude-fable-5-2')
        self.assertEqual(params['api_base'], 'os.environ/FABLE_API_BASE')
        self.assertEqual(params['api_key'], 'os.environ/FABLE_API_KEY')
        self.assertEqual(config['router_settings']['fallbacks'], [])
        for path in (self.inventory, self.config):
            self.assertNotIn(ENV['FABLE_API_KEY'], path.read_text())
            self.assertNotIn('openai', path.read_text().lower())
        if os.name == 'posix':
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o644)
            self.assertEqual(self.inventory.stat().st_mode & 0o777, 0o600)

    def test_invalid_input_preserves_files(self):
        before = self.inventory.read_bytes(), self.config.read_bytes()
        for base in ('', 'http://host', 'https://', 'https://host/', 'https://host/v1',
                     'https://host?', 'https://host#', 'https://u:p@host', 'https://host:0',
                     'https://host:65536', 'https://bad..host', 'https://host\n'):
            with self.subTest(base=base), self.assertRaises(ValueError):
                fable.sync(self.root, dict(ENV, FABLE_API_BASE=base))
        for env in ({'FABLE_API_BASE': ENV['FABLE_API_BASE']}, dict(ENV, FABLE_API_KEY='  '), {}):
            with self.assertRaises(ValueError):
                fable.sync(self.root, env)
        for bad in ('[]', '{', '{"other":false}'):
            (self.state / 'quarantine.json').write_text(bad)
            with self.assertRaises(ValueError):
                fable.sync(self.root, ENV)
        self.assertEqual(before, (self.inventory.read_bytes(), self.config.read_bytes()))

    def test_isolation_and_release(self):
        def callback():
            with patch.object(fable, 'ROOT', self.root), patch.object(os, 'environ', ENV), self.assertRaises(SystemExit) as exit:
                runpy.run_path(str(HERE / 'resync.py'), run_name='__main__')
            self.assertEqual(exit.exception.code, 0)

        before = self.config.read_bytes()
        with quarantine.round_lock(self.state):
            for _ in range(2):
                quarantine.apply(self.state, {fable.NODE: 'quality:answer'}, lambda *_: True, sync=callback)
        self.assertEqual(yaml.safe_load(self.config.read_bytes())['model_list'], [])
        self.assertEqual(json.loads(self.inventory.read_bytes())[0]['id'], fable.NODE)
        release.release(self.state, fable.NODE, sync=callback)
        self.assertEqual(self.config.read_bytes(), before)

    def test_probe_messages(self):
        with patch.dict(sys.modules, {'tiktoken': Mock()}):
            from controller import canary_probe
        row, = json.loads(self.inventory.read_bytes())
        calls = []

        def respond(request):
            self.assertEqual(str(request.url), ENV['FABLE_API_BASE'] + '/v1/messages')
            self.assertEqual(request.method, 'POST')
            self.assertEqual(request.headers['x-api-key'], ENV['FABLE_API_KEY'])
            self.assertNotIn('authorization', request.headers)
            self.assertEqual(json.loads(request.content)['model'], 'claude-fable-5-2')
            answer = canary_probe.CASES[len(calls)][1]
            calls.append(request)
            return httpx.Response(200, json={'usage': {'input_tokens': 300},
                                 'content': [{'type': 'text', 'text': json.dumps(answer)}]})

        env = ENV.copy()
        with patch.object(os, 'environ', env), httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
            self.assertEqual(canary_probe.check(row, client), 'INCONCLUSIVE')
            self.assertFalse(calls)
            env['SUPPLY_CANARY_BASELINES'] = json.dumps({row['id']: [300, 300]})
            self.assertEqual(canary_probe.check(row, client), 'ok')
            self.assertEqual(len(calls), 2)

    def test_atomic_failure(self):
        before = self.config.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError), self.assertRaises(OSError):
            fable.atomic(self.config, b'partial', 0o644)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])


if __name__ == '__main__':
    unittest.main()
