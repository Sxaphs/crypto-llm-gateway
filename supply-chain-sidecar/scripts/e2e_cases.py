"""End-to-end contract checks. Counters come from the upstream, not proxy metadata."""
import collections
import json
from pathlib import Path
import secrets
import time

MODELS = ('claude-sonnet-4-5', 'claude-haiku-4-5')
POOLS = ('tier-official', 'tier-vip', 'tier-lab')


def verify(side, controller, compose, check, report):
    code = Path(__file__).with_name('e2e_client.py').read_bytes()
    marker = 'e2e-private-' + secrets.token_hex(20)
    def api(*args):
        return json.loads(controller('python', '-', *args, stdin=code))
    def calls():
        return collections.Counter(api('stats')['calls'])
    def sync(*args):
        return controller('python','-m','controller.sync_supply',*args)
    def complete(r):
        return r['status'] == 200 and r['sse'] and r['done'] and r['valid'] and not r['error']
    def wait_models(expected):
        end = time.monotonic() + 180
        while time.monotonic() < end:
            try:
                if set(api('models')) == expected:
                    return True
            except RuntimeError:
                pass
            time.sleep(2)
        return False
    def files():
        return {p.relative_to(side): p.read_bytes() for folder in ['litellm','state'] for p in (side/folder).rglob('*') if p.is_file()}
    expected = {p+'/'+m for p in POOLS for m in MODELS}
    start = files()
    dry = sync('--dry-run')
    check('dry-run shows proposed aliases without changing files', files() == start and all(k.encode() in dry for k in expected))
    sync()
    config = side/'litellm/config.yaml'
    actual=json.loads(controller('python','-c',"import os,json,yaml; c=yaml.safe_load(open(os.environ['SUPPLY_CONFIG'])); print(json.dumps(dict(router={k:c['router_settings'][k] for k in ('routing_strategy','allowed_fails','cooldown_time','num_retries','retry_after','retry_policy')},timeouts={n['model_name']:[n['litellm_params']['stream_timeout'],n['litellm_params']['timeout']] for n in c['model_list']},redact_user_api_key_info=c['litellm_settings']['redact_user_api_key_info'])))"))
    report['applied_production_policy']=actual
    check('exact production routing policy', actual['router']==dict(routing_strategy='latency-based-routing',allowed_fails=3,cooldown_time=120,num_retries=2,retry_after=1,retry_policy={'TimeoutErrorRetries':0}) and actual['redact_user_api_key_info'] is True and actual['timeouts']=={alias:([15,90] if alias.startswith('tier-official/') else [5,30]) for alias in expected})
    rows = json.loads((side/'state/inventory.json').read_bytes())
    if isinstance(rows,dict): rows = rows['deployments']
    check('apply inventory six exact deployments',len(rows)==6 and {r['upstream_model'] for r in rows}=={g+m for g in ('cl-cc1-','cl-cc-','claude-of-') for m in MODELS} and config.is_file())
    # Reproduce an old 0600 publication without changing its bytes. Apply must repair it.
    controller('python','-c',"import os; os.chmod(os.environ['SUPPLY_CONFIG'],0o600)")
    unchanged = json.loads(sync())
    modes = json.loads(controller('python','-c',"import os,json,stat; from pathlib import Path; s=Path(os.environ['SUPPLY_STATE']); print(json.dumps([stat.S_IMODE(p.stat().st_mode) for p in [Path(os.environ['SUPPLY_CONFIG']),s/'inventory.json',s/'last-known-good.yaml']]))"))
    check('same-content apply repairs active mode only', unchanged['config_changed'] is False and modes == [0o644,0o600,0o600])
    compose('up','-d','--no-deps','litellm')
    readable=json.loads(compose('exec','-T','litellm','python','-c',"import json,os,stat; p=os.environ['SUPPLY_CONFIG']; s=os.stat(p); print(json.dumps(dict(uid=os.getuid(),owner=s.st_uid,mode=oct(stat.S_IMODE(s.st_mode)),readable=os.access(p,os.R_OK))))"))
    report['proxy_config_access']=readable
    check('official proxy user can read applied config',readable['readable'])
    check('initial live model set',wait_models(expected))
    failures = []
    def case(name, fun):
        try:
            fun()
        except Exception as e:
            failures.append(name)
            report['checks'][name] = 'fail: '+(str(e) if isinstance(e, (ValueError, RuntimeError)) and len(str(e)) < 100 else type(e).__name__)
    def route(mode, model, pool='tier-vip'):
        prefix = 'cl-cc1-' if pool=='tier-vip' else 'cl-cc-'
        target = prefix+model
        api('mode',target,mode)
        before = calls()
        try:
            r = api('request',pool+'/'+model,marker)
            diff = calls()-before
            report.setdefault('observations',{})[mode+' '+pool] = {'upstream_calls':dict(diff),'stream':r}
            check(mode+' attempted specified node',diff[target]>0)
            if pool=='tier-lab':
                check('lab failure never borrows', not complete(r) and (r['status']>=400 or r['error']) and set(diff)=={target})
            elif mode=='ok':
                check('normal SSE has content and DONE',complete(r) and set(diff)=={target})
            else:
                check(mode+' recovered via official SSE',complete(r) and set(diff)=={target,'claude-of-'+model})
                if mode=='slow':
                    check('slow first content from fallback before delayed primary',r['first'] is not None and r['first']<6)
        finally:
            api('mode',target,'ok')
    def cooldown():
        model = MODELS[0]; target = 'cl-cc1-'+model
        ident = next(r['id'] for r in rows if r['upstream_model']==target)
        # A fresh proxy process cannot share an in-memory routing cache with its predecessor.
        def cooldown_ttl():
            keys = compose('exec','-T','supply-redis','redis-cli','--scan').splitlines()
            return max((int(compose('exec','-T','supply-redis','redis-cli','ttl',k.decode())) for k in keys if b'cooldown' in k.lower() and ident.encode() in k), default=-1)
        api('mode',target,'429')
        try:
            for _ in range(12):
                if cooldown_ttl()>0: break
                before=calls(); r=api('request','tier-vip/'+model,marker); diff=calls()-before
                check('repeated fault still falls back',complete(r) and diff['claude-of-'+model]>0 and set(diff)<={target,'claude-of-'+model})
            ttl=cooldown_ttl()
            attempts=calls()[target]-1  # exclude initial healthy stream
            check('distributed cooldown after failure budget exceeded',attempts >= 4 and 105 < ttl <= 120)
            report['cooldown_observation']={'ttl_seconds':ttl,'fault_attempts':attempts}
        finally:
            api('mode',target,'ok')
        compose('restart','-t','1','litellm'); check('fresh proxy ready', wait_models(expected))
        before = calls(); r = api('request','tier-vip/'+model,marker); diff = calls()-before
        check('fresh process honors distributed cooldown',complete(r) and set(diff)=={'claude-of-'+model})
    case('normal stream',lambda:route('ok', MODELS[0]))
    case('429 fallback',lambda:route('429', MODELS[0]))
    case('distributed cooldown',cooldown)
    case('502 fallback',lambda:route('502', MODELS[1]))
    case('lab isolation',lambda:route('502', MODELS[1],'tier-lab'))
    # Do not confuse a prior cooldown with a TTFT-triggered attempt.
    time.sleep(125)
    def timing():
        target='cl-cc1-'+MODELS[0]
        api('mode',target,'slow')
        try:
            slow=api('mock_timing',target); official=api('mock_timing','claude-of-'+MODELS[0])
            report['mock_first_frame_seconds']={'slow':slow,'official':official}
            check('slow mock emits role then delays content six seconds',slow['role'] < 1 and slow['content']-slow['role'] >= 5.95)
            check('official mock emits role then content after 200ms',official['role'] < 1 and .18 <= official['content']-official['role'] < .7)
        finally:
            api('mode',target,'ok')
    case('fixture timing',timing)
    case('TTFT fallback',lambda:route('slow', MODELS[0]))
    def probes():
        model = MODELS[1]; alias='tier-lab/'+model; target='cl-cc-'+model
        ident=next(r['id'] for r in rows if r['upstream_model']==target)
        api('mode',target,'micro')
        original=config.read_bytes()
        def probe(): return json.loads(controller('python','-m','controller.canary_probe'))['nodes']
        def ledger():
            f=side/'state/quarantine.json'; return json.loads(f.read_bytes()) if f.exists() else {}
        def config_entries():
            return json.loads(controller('python','-c',"import json,yaml,os;print(json.dumps(yaml.safe_load(open(os.environ['SUPPLY_CONFIG']))['model_list']))"))
        entries=config_entries(); first=probe()
        check('round one quality failure, no quarantine or alert', first.get(ident)=='quality:token_excess' and len(first)==6 and all(v=='ok' for k,v in first.items() if k!=ident) and not ledger() and config.read_bytes()==original and api('stats')['alerts']==0)
        second=probe(); check('round two removes only affected deployment',second==first and set(ledger())=={ident} and config_entries()==[x for x in entries if x['model_info']['id']!=ident])
        check('hot reload exact live model set',wait_models(expected-{alias}))
        before=calls(); r=api('request',alias,marker); check('removed alias no longer routes',r['status']>=400 and calls()==before)
        sibling=MODELS[0]; before=calls(); r=api('request','tier-lab/'+sibling,marker)
        check('healthy sibling remains routable',complete(r) and set(calls()-before)=={'cl-cc-'+sibling})
        check('webhook delivered once',api('stats')['alerts']==1)
        third=probe(); check('third round webhook deduplicated',set(third)==set(first)-{ident} and api('stats')['alerts']==1)
    case('canary quarantine',probes)
    def privacy():
        reply = 'mock-ok'
        needles = (marker.encode(), reply.encode())
        logs = compose('logs', '--no-color')
        check('request and reply absent from service logs', bool(logs.strip()) and all(n not in logs for n in needles))
        generated = [config, *(p for p in (side/'state').rglob('*') if p.is_file())]
        check('request and reply absent from generated config/state', all(n not in content for p in generated for content in [p.read_bytes()] for n in needles))
        scanner = Path(__file__).with_name('e2e_redis_privacy.py').read_bytes()
        count = int(controller('python', '-', marker, reply, stdin=scanner))
        check('request and reply absent from Redis keys and values', count > 0)
        report['redis_keys_scanned'] = count
    case('zero log',privacy)
    if failures: raise ValueError('one or more functional checks failed')
