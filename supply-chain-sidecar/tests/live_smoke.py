"""Explicit, sequential live smoke test. No batch calls or inference retries."""
import json
import os
import secrets
import sys
import time


def desktop():
    import subprocess
    from test_local_publish import main
    form = '''Add-Type -AssemblyName System.Windows.Forms
$f=New-Object Windows.Forms.Form
$f.Text='Claude Fable 5.2 - Local relay test';$f.Width=520;$f.Height=290;$f.TopMost=$true;$f.StartPosition='CenterScreen'
$boxes=@()
foreach ($label in @('Supplier HTTPS base URL','Coding key (one request)','Distill key (one request)')){
 $y=12+$boxes.Count*59;$l=New-Object Windows.Forms.Label;$l.Text=$label;$l.SetBounds(16,$y,450,20);$f.Controls.Add($l)
 $b=New-Object Windows.Forms.TextBox;$b.SetBounds(16,($y+22),460,25);$b.UseSystemPasswordChar=($boxes.Count -gt 0);$boxes+=$b;$f.Controls.Add($b)
}
$btn=New-Object Windows.Forms.Button;$btn.Text='Run live test';$btn.SetBounds(315,198,160,32);$btn.DialogResult='OK';$f.Controls.Add($btn)
if ($f.ShowDialog() -eq 'OK'){foreach ($b in $boxes){[Console]::WriteLine($b.Text.Trim())}}
'''
    lines = subprocess.run(['powershell.exe','-NoProfile','-Command',form], capture_output=True, check=True, text=True).stdout.splitlines()
    if len(lines)!=3 or not lines[0].startswith('https://') or not all(lines) or lines[1]==lines[2]:
        raise SystemExit('Cancelled or invalid input')
    main(lines)


def exercise():
    import httpx
    origin, coding, distill = json.load(sys.stdin)
    model='claude-fable-5-2'
    client=httpx.Client(base_url='http://127.0.0.1:3000',trust_env=False,timeout=60)
    for _ in range(60):
        try:
            if client.get('/api/status').is_success: break
        except httpx.TransportError: pass
        time.sleep(.5)
    def call(path, auth='', body=None, method=None):
        res=client.request(method or ('GET' if body is None else 'POST'),'/api/'+path,json=body,headers={'Authorization':'Bearer '+auth} if auth else {})
        if not res.is_success or not res.json().get('success',True):
            print('failed',path.split('/')[0],res.status_code,flush=True);raise RuntimeError
        return res.json().get('data',res.json())
    def account(): return dict(username='qa'+secrets.token_hex(4),password=secrets.token_hex(12)+'Aa1')
    root=account();call('setup',body=dict(root,confirmPassword=root['password']))
    admin=call('user/login',body=root)['access_token']
    # Temporary, isolated inference test only; never applied to the payment environment.
    for name,value in [('QuotaForNewUser',100000),('GroupRatio',{'default':1,'coding-vip':1,'distill-vip':.5}),('ModelRatio',{model:1}),('CompletionRatio',{model:1}),('RetryTimes',0)]:
        call('option/',admin,dict(key=name,value=json.dumps(value)),'PUT')
    prefix='admin/supply/'
    for attempt in range(45):
        check=client.get('/api/'+prefix+'overview',headers={'Authorization':'Bearer '+admin},timeout=4)
        if check.status_code==200 and isinstance(check.json().get('suppliers'),list):
            print('manager ready',attempt+1,flush=True)
            break
        if check.status_code not in (502,503,504):
            raise RuntimeError('manager denied')
        time.sleep(1)
    else: raise RuntimeError('manager not ready')
    s=call(prefix+'suppliers',admin,dict(name='Live',base_url=origin,api_format='anthropic'))
    for purpose,secret in [('coding',coding),('distill',distill)]:
        call(prefix+'keys',admin,dict(name=purpose,purpose=purpose,supplier_id=s['id'],api_key=secret,models=[model],enabled=True,tier='vip',allow_batch=purpose=='distill'))
    report=call(prefix+'publish',admin,{})['channel_sync'];assert report['created']==2
    print('channels created',report['created'],flush=True)
    for _ in range(85):
        try:
            r=client.get('http://litellm:4000/v1/models',headers={'Authorization':'Bearer '+os.environ['LITELLM_MASTER_KEY']},timeout=2)
            if r.is_success and len(r.json()['data'])==2:break
        except httpx.HTTPError:pass
        time.sleep(1)
    else:raise RuntimeError('readiness')
    for group in ['coding-vip','distill-vip']:
        user=account();call('user/register',body=user)
        uid=call('user/login',body=user)['user']['id']
        call('user/',admin,dict(id=uid,username=user['username'],group=group),'PUT')
        before=call('user/'+str(uid),admin)['quota']
        print(group,'initial test quota',before,flush=True)
        assert before==100000, 'test account not funded'
        auth=call('user/login',body=user)['access_token']
        call('token/',auth,dict(name='smoke',remain_quota=50000,unlimited_quota=False,expired_time=int(time.time())+600,group=group,model_limits_enabled=True,model_limits=model))
        endpoint='token/'+str(call('token/',auth)['items'][0]['id'])
        key=call(endpoint+'/key',auth,{})['key'];headers={'Authorization':'Bearer sk-'+key.removeprefix('sk-')}
        assert model in [m['id'] for m in client.get('/v1/models',headers=headers).json()['data']]
        if origin == 'https://preflight.invalid':
            print(group,'preflight: model visible, no inference',flush=True)
            continue
        body=dict(model=model,messages=[dict(role='user',content='Return only the number 42.')],max_tokens=512)
        r=client.post('/v1/chat/completions',headers=headers,json=body)
        print(group,'HTTP',r.status_code,flush=True)
        if not r.is_success:
            error = r.json().get('error', {}) if 'json' in r.headers.get('content-type','') else {}
            text = str(error).lower()
            tags = [s for s in ('model','group','token','quota','billing','permission','channel','forbidden','insufficient','balance','price','pre_consume','user','模型','分组','额度','令牌','权限','余额','计费','渠道') if s in text]
            print('failure categories',tags,flush=True)
            if origin=='https://offline.invalid': print(str(error)[:260],flush=True)
            raise RuntimeError('inference')
        data=r.json();usage=data['usage'];assert '42' in data['choices'][0]['message']['content']
        for _ in range(40):
            delta=100000-call('user/'+str(uid),admin)['quota'];spent=50000-call(endpoint,auth)['remain_quota']
            if delta==spent and delta>0:break
            time.sleep(.25)
        print(group,'input',usage.get('prompt_tokens'),'output',usage.get('completion_tokens'),'quota',delta,'token',spent,flush=True)
        assert delta==spent and delta>0


if __name__=='__main__':
    if sys.platform=='win32':desktop()
    else:
        try:exercise()
        except Exception as e:
            import traceback
            print(type(e).__name__,[f.lineno for f in traceback.extract_tb(e.__traceback__) if f.filename=='<string>'],flush=True)
            sys.exit(1)
