"""Provision the test product and launch the local Stripe listener. Never print credentials."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


def product():
    key = os.environ.get('STRIPE_SECRET_KEY', '')
    if not key.startswith(('sk_test_', 'rk_test_')):
        raise SystemExit('test key required')
    lookup = 'demogateway_sandbox_credits_usd_v1'
    client = urllib.request.build_opener(urllib.request.HTTPRedirectHandler())
    def call(path, fields=None):
        headers = {'Authorization':'Bearer '+key}
        if fields:
            headers['Idempotency-Key'] = lookup
        data = urllib.parse.urlencode(fields).encode() if fields else None
        request = urllib.request.Request('https://api.stripe.com/v1/prices'+path, data, headers)
        try:
            with client.open(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise SystemExit(f'Stripe HTTP {exc.code}') from None
        except OSError:
            raise SystemExit('Stripe network error') from None
    found = call('?lookup_keys%5B%5D='+lookup)['data']
    price = found[0] if found else call('', {'currency':'usd','unit_amount':100,'lookup_key':lookup,
        'product_data[name]':'DemoGateway API Credits','product_data[id]':'demogateway_credits_usd_v1'})
    if not (price['livemode'] is False and price['active'] and price['type']=='one_time' and
            price['currency']=='usd' and price['unit_amount']==100 and price['lookup_key']==lookup):
        raise SystemExit('unexpected price')
    print(price['id'])


def launch():
    root = Path(__file__).resolve().parents[1]
    cmd = ['docker','compose','--env-file','.env.stripe.local','-f','docker-compose.stripe.yml','--profile','webhook']
    env = os.environ.copy()
    for k in ('STRIPE_SECRET_KEY','STRIPE_PRICE_ID','STRIPE_WEBHOOK_SECRET'):
        env.pop(k,None)
    def run(*args):
        r = subprocess.run(cmd+list(args),cwd=root,env=env,capture_output=True,timeout=120)
        if r.returncode:
            matches = re.findall(rb'Stripe HTTP [0-9]{3}|Stripe network error|unexpected price|test key required|permission denied|unauthorized|timed out|connection refused|no such host|invalid api key',r.stdout+r.stderr,re.I)
            raise SystemExit('Stage '+args[0]+' failed: '+str(matches))
        return r.stdout
    price = run('run','--rm','--no-deps','-T','provision').strip()
    if not re.fullmatch(rb'price_[A-Za-z0-9_]+',price):
        raise SystemExit('Price validation failed')
    print('Verified sandbox one-time USD 1.00 price',flush=True)
    secret = run('run','--rm','--no-deps','-T','listener','listen','--print-secret','--device-name','demogateway-sandbox').strip()
    if not re.fullmatch(rb'whsec_[A-Za-z0-9_]+',secret):
        raise SystemExit('No CLI signing secret')
    env.update(STRIPE_PRICE_ID=price.decode(),STRIPE_WEBHOOK_SECRET=secret.decode())
    run('up','--no-build','-d','--wait','--wait-timeout','60','checkout','listener')
    print('Checkout and listener started')


if __name__ == '__main__':
    if sys.argv[1:]==['--product']:
        product()
    else:
        launch()
