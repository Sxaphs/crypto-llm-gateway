"""Single supervisor, synchronous reservations before any network await."""
import hashlib
import hmac
import json
import sqlite3
from collections import Counter
from decimal import Decimal

from . import group, meter


def affinity(headers, secret):
    user, session = headers.get('X-Supply-User'), headers.get('X-Supply-Session')
    if not (user and session and secret):
        return None
    digest = hmac.digest(secret.encode(), json.dumps([user, session], separators=(',', ':')).encode(), 'sha256').hex()
    if hmac.compare_digest(digest.encode(), headers.get('X-Supply-Signature', '').encode()):
        return digest
    return None


def blocked(state):
    try:
        data = json.loads((state / 'quarantine.json').read_bytes())
    except FileNotFoundError:
        return set()
    if not isinstance(data, dict):
        raise ValueError('invalid quarantine')
    return set(data)


def basic_counts(prompt, completion):
    return dict(input=prompt, output=completion, write_5m=0, write_1h=0, cache_read=0)


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS usage(key_id TEXT, node TEXT, started REAL, prompt INTEGER,
                completion INTEGER, nano_usd INTEGER, status TEXT);
            CREATE INDEX IF NOT EXISTS recent ON usage(key_id, started);
            CREATE TABLE IF NOT EXISTS meter(ticket INTEGER PRIMARY KEY, details TEXT);
            UPDATE usage SET status='unknown' WHERE status='reserved';
        ''')
        self.busy = Counter()
        self.failures = Counter()
        self.until = Counter()
        self.last = Counter()

    def reserve(self, rows, model, excluded, session, prompt, completion, now, mode='standard'):
        if mode not in ('standard', 'fast'):
            return None
        candidates = []
        for row in rows:
            node, key = row['id'], row['key_id']
            if (group(row) != model or node in excluded or self.until[node] > now
                    or (row['expires_at'] is not None and row['expires_at'] <= now)
                    or self.busy[key] >= row['max_parallel']):
                continue
            pair = meter.plans(row).get(mode)
            if pair is None:
                continue
            snapshot = dict(pair, mode=mode, model=row['model'], group=model,
                            sale_configured=row['model'] in row.get('price_plans', {}))
            if row.get('long_rates'):
                snapshot['long_rates'] = row['long_rates']
            details = meter.price(snapshot, basic_counts(prompt, completion), reserve=True)
            price = details['purchase_nano']
            if price > meter.MAX_SQL:
                continue
            count, tokens = self.db.execute('''SELECT count(*),coalesce(sum(prompt+completion),0)
                FROM usage WHERE key_id=? AND started>?''', (key, now - 60)).fetchone()
            if count >= row['rpm'] or tokens + prompt + completion > row['tpm']:
                continue
            for field, start in [('daily_budget', now // 86400 * 86400), ('balance', 0)]:
                if row[field] is not None:
                    spent, = self.db.execute('SELECT coalesce(sum(nano_usd),0) FROM usage WHERE key_id=? AND started>=?',
                                             (key, start)).fetchone()
                    if spent + price > Decimal(str(row[field])) * 10**9 or row[field] == 0:
                        break
            else:
                rank = (self.busy[key], self.last[key])
                if session and model.startswith('coding-'):
                    rank = hashlib.sha256(json.dumps([session, model, key]).encode()).digest()
                candidates.append((rank, node, details, row))
        if not candidates:
            return None
        _, node, details, row = min(candidates)
        key = row['key_id']
        with self.db:
            ticket = self.db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,'reserved')",
                                     (key, node, now, prompt, completion, details['purchase_nano'])).lastrowid
            self.db.execute('INSERT INTO meter VALUES(?,?)', (ticket, json.dumps(details)))
        self.busy[key] += 1
        self.last[key] = ticket
        return row, ticket

    def finish(self, row, ticket, actual, status, now):
        self.busy[row['key_id']] -= 1
        node = row['id']
        if status == 'failed':
            self.failures[node] += 1
            if self.failures[node] >= 3:
                self.until[node] = now + 120
                self.failures[node] = 0
        elif status == 'ok':
            self.failures[node] = 0
        with self.db:
            if actual is not None:
                if isinstance(actual, tuple):
                    actual = basic_counts(*actual)
                raw, = self.db.execute('SELECT details FROM meter WHERE ticket=?', (ticket,)).fetchone()
                details = meter.price(json.loads(raw), actual)
                if details['purchase_nano'] <= meter.MAX_SQL:
                    self.db.execute('UPDATE usage SET prompt=?,completion=?,nano_usd=? WHERE rowid=?',
                                    (sum(actual.values()) - actual['output'], actual['output'],
                                     details['purchase_nano'], ticket))
                    self.db.execute('UPDATE meter SET details=? WHERE ticket=?', (json.dumps(details), ticket))
            self.db.execute('UPDATE usage SET status=? WHERE rowid=?', (status, ticket))
