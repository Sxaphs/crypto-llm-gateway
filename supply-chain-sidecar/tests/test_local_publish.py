"""Run directly with Python -B on Windows. No host ports or upstream calls."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time


def exercise():
    import httpx
    api = httpx.Client(base_url='http://127.0.0.1:3000/api/', trust_env=False, timeout=30)
    for _ in range(60):
        try:
            if api.get('status').status_code == 200:
                break
        except httpx.TransportError:
            pass
        time.sleep(.5)
    else:
        raise RuntimeError('startup')

    def call(path, body=None, method=None):
        resp = api.request(method or ('GET' if body is None else 'POST'), path, json=body)
        print(path.split('/')[-1] if method != 'PATCH' else 'patch', resp.status_code, flush=True)
        resp.raise_for_status()
        data = resp.json()
        assert data.get('success', True)
        return data.get('data', data)

    pw = secrets.token_hex(10) + 'Az3'
    user = dict(username='qa' + secrets.token_hex(4), password=pw)
    call('setup', dict(user, confirmPassword=pw))
    login = call('user/login', user)
    api.headers['Authorization'] = 'Bearer ' + login['access_token']
    api.headers['New-Api-User'] = str(login['user']['id'])
    prefix = 'admin/supply/'
    for _ in range(20):
        if api.get(prefix+'overview').status_code != 503:
            break
        time.sleep(.5)
    assert not call(prefix+'overview')['suppliers']
    manual = dict(name='Supply / lab', type=1, status=1, group='default', models='test-model',
                  key=secrets.token_hex(24), base_url='https://manual.invalid')
    call('channel/', dict(mode='single', channel=manual))

    def channels():
        return call('channel/?p=1&page_size=30')['items']

    original, = channels()
    assert original['status'] == 1 and original['group'] == 'default'
    supplier = call(prefix+'suppliers', dict(name='Offline', base_url='https://mock.invalid', api_format='openai'))
    rates = dict(input=5, output=25, write_5m=6.25, write_1h=10, cache_read=.5)
    plan = {'test-model': {'standard': dict(purchase=rates, sale=rates)}}
    ids = []
    for purpose, tier in [('lab', 'lab'), ('coding', 'vip')]:
        key = call(prefix+'keys', dict(name=purpose, supplier_id=supplier['id'], purpose=purpose,
                   tier=tier, models=['test-model'], enabled=True, api_key=secrets.token_hex(24), price_plans=plan))
        ids.append(key['id'])

    active = {'lab', 'coding-vip'}
    previous = {}
    for counts in [dict(created=2), dict(unchanged=2), dict(disabled=1, unchanged=1), dict(disabled=1)]:
        if 'disabled' in counts:
            active.remove('lab' if len(active) == 2 else 'coding-vip')
            call(prefix+'keys/'+ids.pop(0), {'enabled': False}, 'PATCH')
        result = call(prefix+'publish', {})
        report = result['channel_sync']
        assert report['status'] == 'ok' and result['published'] == len(active)
        assert all(report[k] == counts.get(k, 0) for k in ('created','updated','disabled','unchanged'))
        rows = channels()
        assert len(rows) == 3 and original in rows
        managed = {r['group']: r for r in rows if r['id'] != original['id']}
        assert set(managed) == {'lab-exp', 'coding-vip'}
        for customer_group, row in managed.items():
            pool = 'lab' if customer_group == 'lab-exp' else customer_group
            assert row['status'] == (1 if pool in active else 2)
            assert row['base_url'] == 'http://litellm:4000' and row['models'] == 'test-model'
            assert json.loads(row['model_mapping']) == {'test-model': pool+'/test-model'}
            assert previous.setdefault(pool, row['id']) == row['id']
        print(counts, 'manual intact; active', sorted(active), flush=True)
        if 'created' in counts:
            with httpx.Client(trust_env=False, timeout=3) as client:
                for attempt in range(60):
                    try:
                        response = client.get('http://litellm:4000/v1/models', headers={
                            'Authorization': 'Bearer '+os.environ['LITELLM_MASTER_KEY']})
                        if not attempt:
                            print('initial models HTTP', response.status_code, flush=True)
                        if response.status_code == 200 and {m['id'] for m in response.json()['data']} == {
                                p+'/test-model' for p in active}:
                            print('models HTTP 200 match, poll', attempt+1, flush=True)
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(1)
                else:
                    print('models NOT ready', flush=True)
                    attempt = -1
    assert attempt >= 0


def main(live=None):
    root = Path(__file__).resolve().parents[1]
    project = 'publish-' + secrets.token_hex(10)
    token, encryption, password, master = [secrets.token_hex(32) for _ in range(4)]
    auth = dict(LITELLM_MASTER_KEY='sk-'+master)
    controller = 'pricing-check-supply-controller:latest'
    state = 'state:/supply/state'
    mounts = [dict(type='bind', source=str(root/'managed_runtime'/name),
                   target='/qa/managed_runtime/'+name, read_only=True, bind={'create_host_path':False})
              for name in ('__init__.py','__main__.py','ledger.py','meter.py','messages.py')]
    services = {
        'db': dict(image='postgres:16-alpine', environment=dict(POSTGRES_PASSWORD=password, POSTGRES_DB='supply'),
                   healthcheck=dict(test=['CMD','pg_isready','-h','127.0.0.1','-U','postgres','-d','supply'],
                                    interval='1s', timeout='3s', retries=40)),
        'supply-controller': dict(image=controller, user='65532:65532', volumes=[state], depends_on={'db':{'condition':'service_healthy'}},
            command=['python','-m','uvicorn','manager.app:app','--host','0.0.0.0','--port','8088'],
            environment=dict(SUPPLY_ADMIN_TOKEN=token, SUPPLY_ENCRYPTION_KEY=encryption,
                             SUPPLY_DATABASE_URL=f'postgresql://postgres:{password}@db/supply')),
        'new-api': dict(image='unified-ui:groups', environment=dict(**auth, SUPPLY_ADMIN_TOKEN=token,
                        SESSION_SECRET=secrets.token_hex(32), SQLITE_PATH='/data/test.db')),
        'state-init': dict(image=controller, volumes=[state], command=['chown','65532:65532','/supply/state']),
        'litellm': dict(image='ghcr.io/berriai/litellm:main-stable', volumes=[state]+mounts,
                        depends_on={'state-init':{'condition':'service_completed_successfully'}},
                        entrypoint=['python','-B','-m','managed_runtime'], working_dir='/qa',
                        environment=dict(**auth, SUPPLY_ENCRYPTION_KEY=encryption, SUPPLY_AFFINITY_SECRET=secrets.token_hex(32))),
        'runner': dict(image=controller, network_mode='service:new-api', environment=auth,
                       command=['python','-c','import time;time.sleep(300)'])}
    for service in services.values():
        service.update(pull_policy='never', logging={'driver':'none'})
        if 'network_mode' not in service:
            service['dns'] = ['127.0.0.1']
    networks = {'default': {'internal': True}}
    if live is not None and live[0]=='https://offline.invalid':
        services['litellm']['entrypoint'] = ['python','-B','-c', '''
import runpy, managed_runtime as runtime
render = runtime.render
def offline(*args, **kwargs):
    cfg, env = render(*args, **kwargs)
    for item in cfg['model_list']:
        item['litellm_params']['mock_response'] = '42'
    return cfg, env
runtime.render = offline
runpy.run_module('managed_runtime',run_name='__main__')
''']
    if live is not None and live[0] not in ('https://offline.invalid','https://preflight.invalid'):
        networks['egress'] = {}
        services['litellm'].pop('dns')
        services['litellm']['networks'] = ['default', 'egress']
        services['litellm']['environment']['LITELLM_LOCAL_MODEL_COST_MAP'] = 'True'
    spec = json.dumps(dict(services=services, volumes={'state':{}}, networks=networks)).encode()
    env = {k:os.environ[k] for k in ('PATH','SYSTEMROOT','WINDIR','PROGRAMFILES','PROGRAMDATA') if k in os.environ}
    env.update(COMPOSE_DISABLE_ENV_FILE='1', DOCKER_CONFIG=str(root/'tests'/project), TEMP=str(root/'tests'), TMP=str(root/'tests'))
    docker = ['docker','--host','npipe:////./pipe/docker_engine']
    compose = docker+['compose','-p',project,'-f','-']

    def run(args, data=None):
        result = subprocess.run(args, input=data, env=env, cwd=root/'tests', capture_output=True, timeout=160)
        if result.returncode:
            raise SystemExit('Docker failed: '+args[len(docker)]+' '+str(result.returncode))
        return result.stdout.strip()

    try:
        run(compose+['up','-d','--no-build','--pull','never'], spec)
        runner = run(compose+['ps','-q','runner'], spec).decode()
        command = ['python','-B','-','exercise']
        payload = Path(__file__).read_bytes()
        if live is not None:
            command = ['python','-B','-c',Path(__file__).with_name('live_smoke.py').read_text(encoding='utf8')]
            payload = json.dumps(live).encode()
        result = subprocess.run(docker+['exec','-i',runner]+command,
                                input=payload, env=env, stderr=subprocess.DEVNULL, timeout=240)
        if result.returncode:
            raise SystemExit('exercise failed')
    finally:
        run(compose+['down','-v','-t','2'], spec)
        for cmd in (['ps','-aq'], ['volume','ls','-q'], ['network','ls','-q']):
            assert not run(docker+cmd+['--filter','label=com.docker.compose.project='+project])
        print('cleanup verified')


if __name__ == '__main__':
    if sys.argv[1:] == ['exercise'] and sys.platform == 'linux':
        try:
            exercise()
        except Exception as exc:
            import traceback
            print(type(exc).__name__, [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == '<stdin>'])
            sys.exit(1)
    elif sys.platform == 'win32' and len(sys.argv) == 1:
        main()
    else:
        sys.exit('Run directly on Windows')
