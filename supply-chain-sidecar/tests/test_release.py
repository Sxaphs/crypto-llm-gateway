from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from controller.quarantine import load, store
from controller.release import release


class ReleaseTests(TestCase):
    def test_failed_render_restores_quarantine_and_renders_again(self):
        with TemporaryDirectory() as directory:
            state = Path(directory)
            q = state / 'quarantine.json'
            original = {'a': 'quality:x', 'b': 'quality:y'}
            store(q, original)
            store(state / 'inventory.json', [{'id': 'a'}, {'id': 'b'}])
            seen = []

            def sync():
                seen.append(load(q, {}))
                if len(seen) == 1:
                    raise RuntimeError('render failed')

            with self.assertRaises(RuntimeError):
                release(state, 'a', sync)
            self.assertEqual(seen, [{'b': 'quality:y'}, original])
            self.assertEqual(load(q, {}), original)

    def test_pending_isolation_is_not_released(self):
        with TemporaryDirectory() as directory:
            state = Path(directory)
            store(state / 'quarantine.json', {'a': 'quality:x'})
            store(state / 'canary.json', {'add': {'a': 'quality:x'}})
            with self.assertRaisesRegex(ValueError, 'pending isolation'):
                release(state, 'a', lambda: self.fail('unexpected render'))
            self.assertIn('a', load(state / 'quarantine.json', {}))
