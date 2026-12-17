"""Verify admin checkbox round-trip in a disposable local instance."""
import re
import secrets
import subprocess
import time

from playwright.sync_api import sync_playwright


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def check():
    cid = docker('run', '-d', '--rm', '--log-driver', 'none', '-p', '127.0.0.1::3000', 'unified-ui:business')
    try:
        url = 'http://' + docker('port', cid, '3000/tcp')
        with sync_playwright() as p:
            api = p.request.new_context(base_url=url)
            for _ in range(30):
                try:
                    if api.get('/api/status').ok:
                        break
                except Exception:
                    pass
                time.sleep(.4)
            pwd = secrets.token_urlsafe(16) + 'Aa1'
            admin = dict(username='previewqa', password=pwd)
            assert api.post('/api/setup', data=dict(admin, confirmPassword=pwd)).json()['success']
            auth = api.post('/api/user/login', data=admin).json()['data']['access_token']
            option = dict(key='GroupRatio', value='{"default":1,"distill":2,"lab-exp":1}')
            assert api.put('/api/option/', headers={'Authorization':'Bearer '+auth}, data=option).json()['success']
            assert api.post('/api/user/register', data=dict(username='buyerqa', password=pwd)).json()['success']
            browser = p.chromium.launch(channel='msedge', args=['--no-proxy-server'])
            page = browser.new_page(locale='zh-CN', viewport={'width':1600,'height':920})
            page.set_default_timeout(10000)
            page.goto(url+'/sign-in')
            page.locator('input:visible').first.fill('previewqa')
            password = page.locator('input[type=password]').first
            password.fill(pwd)
            password.press('Enter')
            page.wait_for_url('**/dashboard/**')
            page.goto(url+'/users')
            edit = page.locator('tr').filter(has_text='buyerqa').get_by_role('button', name='编辑', exact=True)
            edit.click()
            coding = page.get_by_role('checkbox', name=re.compile('Coding'))
            distill = page.get_by_role('checkbox', name=re.compile('Distill'))
            distill.wait_for()
            assert coding.is_checked() and not distill.is_checked()
            distill.check()
            assert coding.is_checked()
            print('Both checked', flush=True)
            with page.expect_response(lambda r:r.url.endswith('/api/user/') and r.request.method=='PUT') as event:
                page.get_by_role('button',name=re.compile('保存')).last.click()
            assert event.value.json()['success']
            page.reload()
            edit.click()
            distill.wait_for()
            assert coding.is_checked() and distill.is_checked()
            print('PASS saved and persisted')
            browser.close()
    finally:
        docker('stop', cid)


if __name__ == '__main__':
    check()
