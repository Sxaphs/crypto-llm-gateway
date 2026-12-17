"""Offline check against the local-only sandbox image. No real Stripe accounts."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def check():
    signing = 'whsec_' + secrets.token_hex(24)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        def start():
            cid = docker('run', '-d', '--rm', '--log-driver', 'none', '-p', '127.0.0.1::3000',
                         '-v', tmp+':/fixture', '-e', 'SQLITE_PATH=/fixture/test.db', '-e', 'STRIPE_SECRET_KEY=sk_test_offline',
                         '--add-host', 'api.stripe.com:127.0.0.1', '-e', 'HTTPS_PROXY=', '-e', 'https_proxy=',
                         '-e', 'STRIPE_PRICE_ID=price_offline', '-e', 'STRIPE_WEBHOOK_SECRET='+signing, 'demogateway-stripe:local')
            url = 'http://' + docker('port', cid, '3000/tcp')
            for _ in range(50):
                try:
                    with client.open(url+'/api/status', timeout=2) as resp:
                        if resp.status == 200:
                            return cid, url
                except OSError:
                    time.sleep(.3)
            docker('stop',cid)
            raise RuntimeError('sandbox unavailable')

        cid, url = start()
        try:
            pwd = secrets.token_urlsafe(16)+'Aa1'
            request = urllib.request.Request(url+'/api/setup', data=json.dumps(dict(username='stripeqa',password=pwd, confirmPassword=pwd)).encode(), headers={'Content-Type':'application/json'})
            assert json.load(client.open(request, timeout=10))['success']
        finally:
            docker('stop','-t','5',cid)
        path = Path(tmp)/'test.db'
        db = sqlite3.connect(path)
        db.executemany('INSERT OR REPLACE INTO options(key,value) VALUES (?,?)', [('payment_setting.compliance_confirmed','true'), ('payment_setting.compliance_terms_version','v1')])
        uid, balance = db.execute("SELECT id,quota FROM users WHERE username='stripeqa'").fetchone()
        db.execute("INSERT INTO top_ups(user_id, amount, money, trade_no, payment_method, payment_provider, status) VALUES (?,5,5,'ref_fixture','stripe','stripe','pending')",(uid,))
        db.commit()
        db.close()
        cid,url = start()
        try:
            login = urllib.request.Request(url+'/api/user/login', data=json.dumps(dict(username='stripeqa', password=pwd)).encode(), headers={'Content-Type':'application/json'})
            auth = json.load(client.open(login, timeout=8))['data']['access_token']
            checkout = urllib.request.Request(url+'/api/user/stripe/pay', data=json.dumps(dict(amount=5, payment_method='stripe')).encode(), headers={'Content-Type':'application/json', 'Authorization':'Bearer '+auth, 'New-Api-User':str(uid)})
            failure = json.load(client.open(checkout, timeout=20))
            assert failure.get('message','').startswith('Stripe Checkout: '), 'Missing safe Checkout diagnostic'
            assert 'sk_test_' not in str(failure) and 'whsec_' not in str(failure)
            print('PASS: offline failure returns safe message')
            def send(bad=False, live=False, **fields):
                session = dict(id='cs_test_fixture',object='checkout.session', mode='payment',status='complete',payment_status='paid',client_reference_id='ref_fixture',customer='cus_fixture',currency='usd',amount_total=500)
                session.update(fields)
                body = json.dumps(dict(id='evt_fixture',object='event',type='checkout.session.completed',livemode=live,data=dict(object=session))).encode()
                now = str(int(time.time()))
                mac = hmac.new(signing.encode(),now.encode()+b'.'+body,hashlib.sha256).hexdigest()
                sig = 't='+now+',v1='+('0'*64 if bad else mac)
                req = urllib.request.Request(url+'/api/stripe/webhook',data=body,headers={'Content-Type':'application/json','Stripe-Signature':sig})
                try:
                    return client.open(req,timeout=8).status
                except urllib.error.HTTPError as exc:
                    return exc.code
            results = [send(bad=True),send(live=True),send(amount_total=499),send(currency='eur'),send(payment_status='unpaid'),send(),send()]
            print('invalid signature, live, amount, currency, unpaid, paid, duplicate:',results)
            assert results == [401,400,400,400,200,200,200]
        finally:
            docker('stop','-t','5',cid)
        db=sqlite3.connect(path)
        assert db.execute('SELECT quota FROM users WHERE id=?',(uid,)).fetchone()[0]-balance == 2500000
        assert db.execute("SELECT status FROM top_ups WHERE trade_no='ref_fixture'").fetchone()[0]=='success'
        db.close()
        print('PASS: USD 5 credited exactly once')


if __name__=='__main__':
    check()
