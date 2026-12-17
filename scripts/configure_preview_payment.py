"""One-time local preview provisioning. Run inside the payment adapter image with /setup mounted RW."""
import json
import os
import re
import sqlite3
from pathlib import Path

from types import SimpleNamespace


def configure():
    settings = SimpleNamespace(epay_pid=os.environ['EPAY_PID'], epay_md5_key=os.environ['EPAY_MD5_KEY'],
                               epay_hmac_key=os.environ['EPAY_HMAC_KEY'])
    if not re.fullmatch(r'[a-zA-Z0-9_+=/.-]{32,}', settings.epay_hmac_key):
        raise SystemExit('Check preview payment environment')
    if not settings.epay_pid.isdigit() or len(settings.epay_md5_key) < 16:
        raise SystemExit('Invalid local cashier configuration')
    path = Path('/setup/.env')
    if path.exists():
        raise SystemExit('Existing local environment: refusing to overwrite')
    data = {
        'PayMethods': json.dumps([{'name':'USDT-BEP20 (BSC)', 'type':'usdt.bsc', 'color':'#BD8700'}]),
        'PayAddress': 'http://127.0.0.1:13005/crypto-pay',
        'EpayId': settings.epay_pid, 'EpayKey': settings.epay_md5_key,
        'ServerAddress': 'http://127.0.0.1:13003',
        'CustomCallbackAddress': 'http://preview-checkout',
        # One New API credit unit is USD 1. Actual USDT is quoted by the adapter.
        'MinTopUp': '1', 'Price': '1', 'USDExchangeRate': '1',
        'general_setting.quota_display_type': 'USD',
    }
    db = sqlite3.connect('file:/setup/test.db?mode=rw', uri=True)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT value FROM options WHERE key='payment_setting.compliance_confirmed'").fetchone() != ('true',):
            raise SystemExit('Payment confirmation required')
        if db.execute("SELECT count(*) FROM top_ups").fetchone()[0] or not db.execute("SELECT 1 FROM users WHERE username='buyer018504' AND quota=0").fetchone():
            raise SystemExit('Unexpected preview state')
        # Do not replace existing options, even on partial installations.
        db.executemany('INSERT INTO options(key,value) VALUES(?,?)', data.items())
        os.umask(0o077)
        with path.open('x', encoding='ascii') as env:
            env.write('EPAY_EXACT_QUOTA_ENABLED=true\nEPAY_HMAC_KEY='+settings.epay_hmac_key+'\n')
    db.close()
    print('Local BSC configuration initialized. No balances changed.')


if __name__=='__main__':
    configure()
