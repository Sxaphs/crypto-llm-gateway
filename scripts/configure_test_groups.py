"""Local 13003 preview only. Merge the pinned New API defaults without reading credentials."""
import json
import os
import secrets
import subprocess
import time

import httpx

MODEL = 'claude-fable-5-2'


def docker(*args, payload=None):
    return subprocess.check_output(['docker', *args], input=payload, text=True, env={**os.environ, 'MSYS_NO_PATHCONV':'1'}).strip()


def defaults():
    cid = docker('run','-d','--rm','--log-driver','none','-p','127.0.0.1::3000','unified-ui:groups')
    try:
        with httpx.Client(base_url='http://'+docker('port',cid,'3000/tcp'),trust_env=False) as client:
            for _ in range(30):
                try:
                    if client.get('/api/status').is_success: break
                except httpx.HTTPError: pass
                time.sleep(.4)
            admin = dict(username='previewqa',password=secrets.token_urlsafe(20)+'Aa1')
            assert client.post('/api/setup',json=dict(admin,confirmPassword=admin['password'])).json()['success']
            login=client.post('/api/user/login',json=admin).json()['data']
            rows=client.get('/api/option/',headers={'Authorization':'Bearer '+login['access_token']}).json()['data']
            return {r['key']:json.loads(r['value']) for r in rows if r['key'] in ('ModelRatio','CompletionRatio','CacheRatio','CreateCacheRatio','GroupRatio')}
    finally:
        docker('stop',cid)


APPLY = '''
import sqlite3,json
db=sqlite3.connect('file:/db/test.db?mode=rw',uri=True)
with db:
    db.execute('BEGIN IMMEDIATE')
    assert db.execute("SELECT value FROM options WHERE key='ServerAddress'").fetchone()==('http://127.0.0.1:13003',)
    for key,config in ratios.items():
        old=db.execute('SELECT value FROM options WHERE key=?',(key,)).fetchone()
        if old and json.loads(old[0])!=config: raise ValueError('Refusing to overwrite modified setting: '+key)
        db.execute('INSERT OR IGNORE INTO options(key,value) VALUES(?,?)',(key,json.dumps(config)))
    for pool,group in [('coding-official','default'),('distill-official','distill'),('lab','lab-exp')]:
        rows=db.execute('SELECT id,[group],name FROM channels WHERE tag=? AND remark=?',('supply-chain-sidecar:v1','supply-chain-sidecar:v1:'+pool)).fetchall()
        assert len(rows)==1
        cid,old,name=rows[0]
        assert old in (pool,group) and name=='Supply / '+pool
        db.execute('UPDATE channels SET [group]=? WHERE id=?',(group,cid))
        assert db.execute('UPDATE abilities SET [group]=? WHERE channel_id=? AND [group]=?',(group,cid,old)).rowcount>0
    print('Updated groups and rates; no token or balance changes.')
'''

if __name__=='__main__':
    rates=defaults()
    for k,ratio in [('ModelRatio',1),('CompletionRatio',1),('CacheRatio',0.1),('CreateCacheRatio',1.25)]:
        rates[k][MODEL]=ratio
    rates['GroupRatio'].update({'default':1,'distill':2,'lab-exp':1})
    rates['UserUsableGroups']={'default':'Coding'}
    rates['group_ratio_setting.group_special_usable_group']={
        'distill':{'-:default':'','+:distill':'Distillation'},
        'lab-exp':{'-:default':'','+:lab-exp':'Lab'}}
    print(docker('run','--rm','-i','--network','none','-v','pricing-check_preview:/db','python:3.12-slim','python','-',payload='ratios='+repr(rates)+'\n'+APPLY))
