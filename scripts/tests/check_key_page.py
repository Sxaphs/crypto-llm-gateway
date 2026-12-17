"""Browser check against a disposable loopback-only New API instance."""
import secrets
import subprocess
import time
from playwright.sync_api import sync_playwright


def test_page():
    def docker(*args):
        return subprocess.check_output(['docker', *args], text=True).strip()
    cid = docker('run', '-d', '--rm', '--log-driver', 'none', '-p', '127.0.0.1::3000', 'unified-ui:endpoints')
    try:
        url = 'http://' + docker('port', cid, '3000/tcp')
        with sync_playwright() as p:
            b = p.chromium.launch(channel='msedge', args=['--no-proxy-server'])
            page = b.new_page(locale='zh-CN',permissions=['clipboard-write'])
            page.set_default_timeout(10000)
            for _ in range(30):
                try:
                    if page.request.get(url+'/api/status').ok: break
                except Exception: pass
                time.sleep(.4)
            pwd = secrets.token_urlsafe(18)+'Z4'
            assert page.request.post(url+'/api/setup',data=dict(username='testadmin',password=pwd,confirmPassword=pwd)).json()['success']
            page.goto(url+'/sign-in'); page.locator('input:visible').first.fill('testadmin')
            password=page.locator('input[type=password]').first
            password.fill(pwd); password.press('Enter');page.wait_for_url('**/dashboard/**')
            models=[]
            page.route('**/api/user/models',lambda r:r.fulfill(json={'success':True,'data':models}))
            page.on('pageerror',lambda e:print(e.name,e.message[:100]))
            page.goto(url+'/keys'); guide=page.locator('section').filter(has_text='Anthropic SDK').last
            guide.get_by_text(url+'/v1',exact=True).wait_for();guide.get_by_text(url,exact=True).wait_for()
            guide.get_by_text('当前账号暂无可用模型',exact=False).or_(guide.get_by_text('No models available',exact=False)).first.wait_for()
            models.extend(['test-model','test-model']);page.reload()
            name=guide.get_by_text('test-model',exact=True);name.wait_for();assert name.count()==1
            page.evaluate('''() => Object.defineProperty(navigator, 'clipboard', {value: {writeText: async value => {window.qaCopied=value}}})''')
            for value in [url+'/v1', url, url+'/v1/models', 'test-model']:
                guide.locator('button[aria-label$=" '+value+'"]').click()
                page.wait_for_function('v=>window.qaCopied===v',arg=value)
            page.set_viewport_size({'width':390,'height':844});assert name.is_visible()
            assert guide.evaluate('e => e.scrollWidth <= e.clientWidth + 1')
            print('PASS: 3 endpoint copies, empty state, model copy, mobile width')
            b.close()
    finally:
        docker('stop',cid)


if __name__=='__main__':
    test_page()
