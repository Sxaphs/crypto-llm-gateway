"""Exercise both site modes against a disposable loopback instance."""
import secrets
import time
from urllib.parse import urlsplit
from check_business_access import docker, sync_playwright


def check():
    cid = docker('run', '-d', '--rm', '--log-driver', 'none', '-p', '127.0.0.1::3000', 'unified-ui:site-mode')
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
            for origin, label in [(url, '本地测试'), ('https://gateway.example', '正式用户端'), ('http://127.0.0.1:13013', '生产环境管理后台')]:
                page = browser.new_page(locale='zh-CN', viewport={'width':1600,'height':920})
                page.set_default_timeout(10000)
                def local(route):
                    if not route.request.url.startswith(origin + '/'):
                        return route.abort()
                    route.fulfill(response=route.fetch(url=url+route.request.url[len(origin):], max_redirects=0))
                page.route('**/*', local)
                page.goto(origin+'/sign-in')
                page.locator('input:visible').first.fill('previewqa')
                password = page.locator('input[type=password]').first
                password.fill(pwd)
                password.press('Enter')
                page.wait_for_url('**/dashboard/**')
                page.get_by_text(label, exact=True).first.wait_for()
                links = page.locator('a[href]').evaluate_all('(links)=>links.map(a=>a.pathname)')
                assert '/keys' in links and ('/channels' in links) == (label != '正式用户端'), links
                print('PASS', label)
                page.close()
            browser.close()
    finally:
        docker('stop', '-t', '2', cid)


if __name__ == '__main__':
    check()
