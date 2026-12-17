"""Local persistent canary state. SUPPLY_STATE must be shared by sync and probe."""
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path


def load(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def store(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as f:
        temp = Path(f.name)
        try:
            json.dump(value, f, sort_keys=True, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def round_lock(state):
    with (state / 'canary.lock').open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def render():
    subprocess.run([sys.executable, '-m', 'controller.sync_supply'], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)


def apply(state, results, notify, sync=render):
    """Caller holds round_lock. Quality-only streaks; release is manual. Journal transitions before effects."""
    path = state / 'canary.json'
    ledger = load(path, {})
    qpath = state / 'quarantine.json'

    def replay():
        if 'add' in ledger:
            q = load(qpath, {})
            q.update(ledger['add'])
            store(qpath, q)
            sync()
            del ledger['add']
            store(path, ledger)

    replay()
    q = load(qpath, {})
    prev = ledger.get('streak', {})
    streak = {k: min(2, prev.get(k, 0) + 1) for k, v in results.items()
              if v.startswith('quality:') and k not in q}
    add = {k: results[k] for k, n in streak.items() if n == 2}
    ledger['streak'] = {k: n for k, n in streak.items() if k not in add}
    if add:
        ledger['add'] = add
        ledger.setdefault('alerts', {}).update(add)
    store(path, ledger)
    replay()
    for k, reason in list(ledger.get('alerts', {}).items()):
        if notify(k, reason):
            del ledger['alerts'][k]
            store(path, ledger)
