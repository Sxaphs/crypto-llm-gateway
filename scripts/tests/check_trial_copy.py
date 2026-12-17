"""Check the trial menu in a disposable instance without touching the OS clipboard."""
import secrets
import time
from check_business_access import docker, sync_playwright


def check():
    cid = docker('run', '-d', '--rm', '--log-driver', 'none', '-p', '127.0.0.1::3000', 'unified-ui:trial-copy')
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
            assert api.post('/api/setup', data=dict(username='previewqa', password=pwd, confirmPassword=pwd)).json()['success']
            browser = p.chromium.launch(channel='msedge', args=['--no-proxy-server'])
            page = browser.new_page(locale='zh-CN', viewport={'width':1600,'height':920})
            page.set_default_timeout(8000)
            page.add_init_script('Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>window.copied=text}})')
            page.goto(url+'/sign-in')
            page.locator('input:visible').first.fill('previewqa')
            password = page.locator('input[type=password]').first
            password.fill(pwd)
            password.press('Enter')
            page.wait_for_url('**/dashboard/**')
            now = int(time.time())
            row = dict(id=1, name='TrialQA', key='masked', status=1, remain_quota=2500000, used_quota=0, unlimited_quota=False, expired_time=now+3600, created_time=now, accessed_time=now, group='default', model_limits_enabled=True, model_limits='mock-model')
            page.route('**/api/token/?*', lambda r: r.fulfill(json=dict(success=True, data=dict(items=[row],total=1,page=1,page_size=10))))
            page.route('**/api/token/1/key', lambda r: r.fulfill(json=dict(success=True, data=dict(key='offline-example'))))
            page.goto(url+'/keys')
            tr = page.locator('tr').filter(has_text='TrialQA')
            tr.locator('button').last.click()
            page.get_by_text('一键复制测试信息', exact=True).click()
            page.wait_for_function('!!window.copied')
            assert page.evaluate('''() => ['https://api.gateway.example/v1','mock-model','Coding','UTC','offline-example','剩余额度'].every(s=>window.copied.includes(s))''')
            print('PASS trial copy')
            browser.close()
    finally:
        docker('stop', '-t', '2', cid)


if __name__ == '__main__':
    check()
