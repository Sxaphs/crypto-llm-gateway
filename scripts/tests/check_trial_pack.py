"""Local-only trial pack integration check. No real supplier or clipboard."""
import secrets
import sqlite3
import tempfile
import time
from pathlib import Path
from check_business_access import docker, sync_playwright


def check():
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        cid = docker('run','-d','--rm','--log-driver','none','-p','127.0.0.1::3000','-v',tmp+':/fixture','-e','SQLITE_PATH=/fixture/test.db','unified-ui:trialpack')
        try:
            url = 'http://' + docker('port',cid,'3000/tcp')
            with sync_playwright() as p:
                api = p.request.new_context(base_url=url)
                for _ in range(40):
                    try:
                        if api.get('/api/status').ok:
                            break
                    except Exception:
                        pass
                    time.sleep(.4)
                pwd = secrets.token_urlsafe(16)+'Aa1'
                assert api.post('/api/setup',data=dict(username='previewqa',password=pwd,confirmPassword=pwd)).json()['success']
                docker('stop','-t','5',cid)
                db = sqlite3.connect(Path(tmp)/'test.db')
                db.execute('UPDATE users SET quota=50000000, "group"=\'biz-cd\' WHERE username=\'previewqa\'')
                db.execute('INSERT OR REPLACE INTO options(key,value) VALUES (?,?)',('GroupRatio','{"default":1,"distill":1.3333333333333333}'))
                for i,pool in enumerate(['coding-alpha','coding-beta','distill-gamma','coding-delta']):
                    group='distill' if i==2 else 'default'
                    db.execute('INSERT INTO channels(id,name,"group",models,status,type,key) VALUES(?,?,?,?,1,14,?)',(i+1,pool,group,pool+'/claude-opus-5-5','mock'))
                    db.execute('INSERT INTO abilities("group",model,channel_id,enabled) VALUES(?,?,?,1)',(group,pool+'/claude-opus-5-5',i+1))
                db.commit()
                db.close()
                cid = docker('run','-d','--rm','--log-driver','none','-p','127.0.0.1::3000','-v',tmp+':/fixture','-e','SQLITE_PATH=/fixture/test.db','unified-ui:trialpack')
                url='http://'+docker('port',cid,'3000/tcp')
                browser=p.chromium.launch(channel='msedge',args=['--no-proxy-server'])
                page=browser.new_page(locale='zh-CN',viewport={'width':1600,'height':920})
                page.set_default_timeout(10000)
                page.add_init_script('Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>window.copied=text}})')
                for _ in range(40):
                    try:
                        if api.get(url+'/api/status').ok:
                            break
                    except Exception:
                        pass
                    time.sleep(.4)
                db=sqlite3.connect(Path(tmp)/'test.db')
                for i,pool in enumerate(['coding-alpha','coding-beta','distill-gamma','coding-delta']):
                    db.execute('INSERT OR REPLACE INTO abilities("group",model,channel_id,enabled) VALUES(?,?,?,1)',('distill' if i==2 else 'default',pool+'/claude-opus-5-5',i+1))
                db.commit()
                db.close()
                page.goto(url+'/sign-in')
                page.locator('input:visible').first.fill('previewqa')
                pw=page.locator('input[type=password]').first
                pw.fill(pwd)
                pw.press('Enter')
                page.wait_for_url('**/dashboard/**')
                page.goto(url+'/keys')
                page.get_by_text('生成四组试用包',exact=True).click()
                page.get_by_text('生成四把试用令牌',exact=True).click()
                page.locator('dialog textarea, dialog [role=alert]').first.wait_for()
                if page.locator('dialog [role=alert]').count():
                    raise AssertionError(page.locator('dialog [role=alert]').first.inner_text())
                page.get_by_text('复制全部测试信息',exact=True).click()
                assert page.evaluate('''() => window.copied.includes('每把 $10') && window.copied.includes('https://api.gateway.example/v1') && window.copied.split('：sk-').length===5''')
                browser.close()
                docker('stop','-t','5',cid)
                cid=None
                db=sqlite3.connect(Path(tmp)/'test.db')
                rows=db.execute('select remain_quota,expired_time-created_time,model_limits,allow_user_quota_query from tokens where name like \'TrialPack-%\'').fetchall()
                db.close()
                assert len(rows)==4 and len({r[2] for r in rows})==4 and all(r[0]==5000000 and r[1]==604800 and not r[3] for r in rows), rows
                print('PASS: four scoped tokens, $10 each, 7 days, copied locally')
        finally:
            if cid:
                docker('stop','-t','2',cid)


if __name__=='__main__':
    check()
