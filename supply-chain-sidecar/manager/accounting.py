"""Read-only view of runtime reservations. Never instantiate Ledger: it recovers tickets on startup."""
from contextlib import closing
from dataclasses import dataclass, field
import json
from decimal import Decimal
import sqlite3


@dataclass(frozen=True)
class Usage:
    total: int = 0
    today: int = 0
    ok_total: int = 0
    ok_today: int = 0
    metrics: dict = field(default_factory=lambda: dict.fromkeys(
        ('purchase_nano', 'sale_nano', 'cache_read', 'input', 'write_5m', 'write_1h'), 0))


def add_metrics(db, usage):
    # Older ledgers only have usage. Estimated sales never affect admission or balances.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meter'").fetchone():
        return
    rows = db.execute('''SELECT u.key_id, m.details FROM meter m JOIN usage u ON u.rowid=m.ticket
                         WHERE u.started>=0 AND u.status='ok' ''')
    for ident, raw in rows:
        metrics = usage[ident].metrics
        try:
            details = json.loads(raw)
            values = {k: (details if k.endswith('_nano') else details['counts'])[k] for k in metrics}
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
        if all(type(v) is int and v >= 0 for v in values.values()):
            for k, v in values.items():
                metrics[k] += v


def read_usage(directory, now, key_id=None):
    path = directory / 'runtime.sqlite3'
    try:
        path.stat()
    except FileNotFoundError:
        return 'missing', {}  # Before first runtime startup, do not create the file.
    except OSError:
        return 'unavailable', {}
    start = now // 86400 * 86400
    sql = '''SELECT key_id, SUM(nano_usd),
             SUM(CASE WHEN started>=:start THEN nano_usd ELSE 0 END),
             SUM(CASE WHEN status='ok' THEN nano_usd ELSE 0 END),
             SUM(CASE WHEN status='ok' AND started>=:start THEN nano_usd ELSE 0 END)
             FROM usage WHERE started>=0'''
    if key_id is not None:
        sql += ' AND key_id=:key'
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=.5)) as db:
            db.execute('BEGIN')
            rows = db.execute(sql + ' GROUP BY key_id', {'start': start, 'key': key_id})
            usage = {ident: Usage(*values) for ident, *values in rows}
            if key_id is None:
                add_metrics(db, usage)
            return 'ready', usage
    except (sqlite3.Error, OSError):
        return 'unavailable', {}


def limits(key, usage, probes):
    # The stored balance already reflects probe debits. Runtime applies its own ledger
    # to the unadjusted snapshot, so these numbers are for display and admission only.
    remaining = None if key['balance'] is None else max(0, Decimal(str(key['balance'])) - Decimal(usage.total).scaleb(-9))
    daily = Decimal(usage.today).scaleb(-9) + Decimal(str(probes))
    budget = None if key['daily_budget'] is None else max(0, Decimal(str(key['daily_budget'])) - daily)
    return remaining, budget
