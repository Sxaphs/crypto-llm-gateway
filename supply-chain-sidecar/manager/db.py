"""One short transaction per operation. No connection or configuration at import."""
from contextlib import contextmanager
import json
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict
from fastapi import HTTPException


class Store:
    def __init__(self, conn):
        self.conn = conn

    def all(self, kind):
        rows = self.conn.execute('SELECT body FROM supply_records WHERE kind=%s ORDER BY id', (kind,))
        return [json.loads(row[0]) for row in rows]

    def get(self, kind, ident):
        row = self.conn.execute('SELECT body FROM supply_records WHERE kind=%s AND id=%s',
                                (kind, ident)).fetchone()
        if not row:
            raise HTTPException(404, 'Not found')
        return json.loads(row[0])

    def save(self, kind, record):
        self.conn.execute('''INSERT INTO supply_records(kind,id,body) VALUES (%s,%s,%s)
            ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body''',
            (kind, record['id'], json.dumps(record, allow_nan=False)))

    def audit(self, action, target='', ok=True):
        event = dict(created_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                     action=action, target=target, ok=ok)
        self.conn.execute('INSERT INTO supply_audit(event) VALUES (%s)', (json.dumps(event),))

    def events(self):
        return [json.loads(row[0]) for row in self.conn.execute(
            'SELECT event FROM supply_audit ORDER BY seq DESC LIMIT 100')]


@contextmanager
def transaction(url, *, initialize=False, readonly=False):
    if not url.startswith(('postgres://', 'postgresql://')) or conninfo_to_dict(url).get('dbname') != 'supply':
        raise ValueError('Expected a dedicated supply database')
    with psycopg.connect(url, connect_timeout=5) as conn:
        if conn.info.dbname != 'supply':
            raise ValueError('Unexpected database')
        if readonly:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        elif initialize:
            conn.execute('SELECT pg_advisory_xact_lock(8088001)')
            conn.execute('''CREATE TABLE IF NOT EXISTS supply_records (
                kind text NOT NULL, id text NOT NULL, body text NOT NULL, PRIMARY KEY(kind,id))''')
            conn.execute('''CREATE TABLE IF NOT EXISTS supply_audit (
                seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, event text NOT NULL)''')
        elif not conn.execute('SELECT pg_try_advisory_xact_lock(8088001)').fetchone()[0]:
            # Never queue probes, even across uvicorn workers. Also serialize rotations and publication.
            raise HTTPException(409, 'Manager busy')
        yield Store(conn)
