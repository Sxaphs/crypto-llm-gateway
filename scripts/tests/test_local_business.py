"""Run directly with Python. Only ephemeral Docker loopback, no host API target."""
import http.client
import http.server
import json
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time


def launch():
    docker = ['docker', '--host', 'npipe:////./pipe/dockerDesktopLinuxEngine']
    run = docker + ['run', '--pull=never', '--log-driver=none']
    port = str(20000 + secrets.randbelow(10000))
    cid = subprocess.check_output(run + ['-d', '--network=none', '--tmpfs=/data',
        '-e', 'PORT=' + port, 'unified-ui:business'], text=True).strip()
    try:
        return subprocess.run(run + ['--rm', '-i', '--network=container:' + cid,
            'python:3.12-slim', 'python', '-Bu', '-', port],
            input=Path(__file__).read_bytes(), timeout=100).returncode
    finally:
        subprocess.run(docker + ['rm', '-fv', cid], check=True, stdout=subprocess.DEVNULL)


MODEL = 'local-business'


class Mock(http.server.BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path != '/v1/chat/completions' or body['model'] != MODEL:
            return self.send_error(400)
        Mock.hits += 1
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(dict(id='chatcmpl-local', model=MODEL,
            object='chat.completion', created=int(time.time()),
            choices=[dict(index=0, message=dict(role='assistant', content='local-ok'), finish_reason='stop')],
            usage=dict(prompt_tokens=100, completion_tokens=20, total_tokens=120))).encode())


def request(path, auth=None, body=None, method=None, denied=False):
    conn = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=8)
    headers = {'Content-Type': 'application/json', 'Accept-Language': 'en'}
    if auth:
        headers['Authorization'] = 'Bearer ' + auth
    try:
        conn.request(method or ('POST' if body is not None else 'GET'), path,
                     None if body is None else json.dumps(body), headers)
        resp = conn.getresponse()
        data = json.load(resp)
    finally:
        conn.close()
    if denied:
        assert resp.status in (401, 403, 429) and 'error' in data
        return resp.status
    if resp.status != 200 or data.get('success') is False:
        msg = str(data).lower()
        hints = [s for s in ('quota', 'group', 'password', 'verification', 'invalid', 'model', 'channel', 'price', 'expired', 'permission', 'disabled', 'ssrf', 'forbidden') if s in msg]
        sys.exit(f'FAIL {path} HTTP {resp.status} categories={hints}')
    return data.get('data') if path.startswith('/api/') else data


def exercise():
    for _ in range(80):
        try:
            assert not request('/api/setup')['status']
            break
        except OSError:
            time.sleep(.25)
    else:
        sys.exit('FAIL startup')
    print('isolated port', sys.argv[1])
    server = http.server.HTTPServer(('127.0.0.1', 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def account():
        return dict(username='qa' + secrets.token_hex(5), password='Q8!' + secrets.token_hex(10))

    def login(creds):
        return request('/api/user/login', body=creds)['access_token']

    root = account()
    request('/api/setup', body=dict(root, confirmPassword=root['password']))
    admin = login(root)
    assert request('/api/user/self', admin)['role'] == 100
    print('PASS root login')
    for name, value in [('QuotaForNewUser', 100000), ('GroupRatio', {'default': 1, 'solo': .5}), ('ModelPrice', {MODEL: .01})]:
        request('/api/option/', admin, dict(key=name, value=json.dumps(value)), 'PUT')
    request('/api/channel/', admin, dict(mode='single', channel=dict(name='mock', type=1,
        key=secrets.token_hex(20), models=MODEL, group='default,solo', status=1,
        base_url=f'http://127.0.0.1:{server.server_port}')))
    chat = dict(model=MODEL, messages=[dict(role='user', content='hello')])
    for group, cost in [('default', 5000), ('solo', 2500)]:
        creds = account()
        request('/api/user/register', body=creds)
        uid = request('/api/user/self', login(creds))['id']
        path = f'/api/user/{uid}'
        request('/api/user/', admin, dict(id=uid, username=creds['username'],
                group=group, remark='trial', quota=100000), 'PUT')
        info = request(path, admin)
        assert info['group'] == group and info['remark'] == 'trial' and info['quota'] == 100000
        print('PASS register/login remark=trial group=' + group)
        user = login(creds)

        def issue(name, limit, expiry):
            request('/api/token/', user, dict(name=name, remain_quota=limit, unlimited_quota=False,
                expired_time=expiry, group=group, model_limits_enabled=True, model_limits=MODEL))
            row = next(t for t in request('/api/token/', user)['items'] if t['name'] == name)
            assert row['remain_quota'] == limit and not row['unlimited_quota'] and row['expired_time'] == expiry
            endpoint = '/api/token/' + str(row['id'])
            key = request(endpoint + '/key', user, {})['key']
            return endpoint, 'sk-' + key.removeprefix('sk-')

        endpoint, token = issue('trial', cost, int(time.time()) + 3600)
        assert [m['id'] for m in request('/v1/models', token)['data']] == [MODEL]
        print('PASS models', MODEL, 'limit', cost)
        hits = Mock.hits
        reply = request('/v1/chat/completions', token, chat)
        assert reply['choices'][0]['message']['content'] == 'local-ok'
        for _ in range(40):
            balance = request(path, admin)['quota']
            remaining = request(endpoint, user)['remain_quota']
            if balance == 100000 - cost and remaining == 0:
                break
            time.sleep(.2)
        print(group, 'charged', 100000 - balance, 'token remaining', remaining)
        assert balance == 100000 - cost and remaining == 0
        print('exhausted HTTP', request('/v1/chat/completions', token, chat, denied=True))
        if group == 'solo':
            expiry = int(time.time()) + 4
            _, short = issue('short', 10000, expiry)
            assert request('/v1/models', short)['data']
            time.sleep(max(0, expiry + 1 - time.time()))
            print('expired HTTP', request('/v1/chat/completions', short, chat, denied=True))
        assert Mock.hits == hits + 1 and request(path, admin)['quota'] == balance
    print('PASS mock hits', Mock.hits)
    for name, value in [('GroupRatio', {'default': 1, 'distill': 2, 'lab-exp': 1}),
                        ('UserUsableGroups', {'default':'Coding'}),
                        ('group_ratio_setting.group_special_usable_group', {'distill':{'-:default':'','+:distill':'Distillation'}})]:
        request('/api/option/', admin, dict(key=name, value=json.dumps(value)), 'PUT')
    request('/api/channel/', admin, dict(mode='single', channel=dict(name='distill', type=1,
        key=secrets.token_hex(20), models=MODEL, group='distill', status=1,
        base_url=f'http://127.0.0.1:{server.server_port}')))
    def grant(profile):
        request('/api/user/', admin, dict(id=uid, username=creds['username'],group=profile), 'PUT')
        assert request(path, admin)['group'] == profile
    grant('biz-cd')
    user = login(creds)
    assert set(request('/api/user/self/groups', user)) == {'default', 'distill'}
    group = 'default'
    a, coding = issue('coding', 30000, int(time.time())+600)
    group = 'distill'
    b, distill = issue('distill', 30000, int(time.time())+600)
    start = request(path, admin)['quota']
    for key in (coding, distill):
        assert request('/v1/chat/completions', key, chat)['choices'][0]['message']['content']=='local-ok'
    assert request(path, admin)['quota'] == start-15000
    assert request(a, user)['remain_quota']==25000 and request(b, user)['remain_quota']==20000
    print('PASS shared balance, Coding 5000 / Distill 10000')
    grant('default')
    hits=Mock.hits
    assert request('/v1/chat/completions',distill,chat,denied=True)==403
    assert Mock.hits==hits and request(path,admin)['quota']==start-15000
    request('/v1/chat/completions',coding,chat)
    assert request(path,admin)['quota']==start-20000
    print('PASS revoked distill denied, Coding still works')
    grant('distill')
    assert request('/v1/chat/completions',coding,chat,denied=True)==403
    request('/v1/chat/completions',distill,chat)
    assert request(path,admin)['quota']==start-30000
    print('PASS revoked Coding denied, Distill still works')


if __name__ == '__main__':
    if __file__ != '<stdin>':
        sys.exit(launch())
    try:
        exercise()
    except Exception as exc:
        tb = exc.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        sys.exit(f'FAIL {type(exc).__name__} line {tb.tb_lineno}')
