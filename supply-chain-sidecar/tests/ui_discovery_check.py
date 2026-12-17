"""Offline Playwright smoke test. No credentials or network required."""
from pathlib import Path
from playwright.sync_api import sync_playwright


def check():
    html = (Path(__file__).resolve().parents[1] / 'manager/index.html').read_text(encoding='utf8')
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge')
        page = browser.new_page()
        page.set_default_timeout(3000)
        page.on('pageerror', lambda error: print(error.message))
        page.set_content('<iframe width="1150" height="680"></iframe>')
        page.locator('iframe').evaluate('(f,html)=>{f.srcdoc=html}', html)
        frame = page.frames[1]
        frame.locator('nav button').first.wait_for()
        frame.evaluate('''() => {
          const key={id:'1',supplier_id:'2',name:'QA',models:['first'],enabled:true,purpose:'coding',tier:'official',allow_probe:true};
          window.dispatchEvent(new CustomEvent('supply-connect',{detail:async(path,method,body)=>{
            if(path==='overview')return {suppliers:[{id:'2',name:'vendor',enabled:true}],keys:[key],audit:[]};
            if(path==='discover')return {models:['first','second']};
            if(path==='keys/1/discover')return {models:['second','first','second']};
            if(path==='keys/1'&&method==='PATCH'){Object.assign(key,body);window.saved=body.models;return key}
            throw 403
          }}))
        }''')
        def click(text):
            frame.get_by_role('button', name=text, exact=True).first.click()
        click('＋ 新增 Key')
        resources = frame.get_by_label('厂家资源标签', exact=False)
        assert resources.locator('option').all_text_contents() == ['未指定','Provider A','Provider B','Provider C','Provider D']
        resources.select_option('Provider A')
        frame.locator('#fields input[type=password]').fill('mock-only')
        models = frame.locator('#fields textarea').first
        models.fill('manual')
        click('发现模型')
        frame.get_by_placeholder('搜索发现的模型').fill('sec')
        click('全选匹配')
        assert models.input_value().splitlines() == ['manual', 'second']
        frame.get_by_label('second', exact=True).uncheck()
        assert models.input_value() == 'manual'
        frame.locator('#cancel').click()
        click('Key 管理');click('发现模型');click('确认发现模型')
        assert frame.get_by_label('first', exact=True).is_checked()
        frame.get_by_label('second', exact=True).check()
        frame.get_by_label('first', exact=True).uncheck()
        click('保存模型');assert frame.evaluate('window.saved') == ['second']
        click('预算与价格');click('模型定价');click('添加快速');click('添加批量')
        assert frame.locator('.quote').count() == 3
        for card in frame.locator('.quote').all():
            assert card.locator('.rates input').count() == 10
            assert card.locator('.profit-sim input:visible').count() == 0
            assert card.locator('.rates').evaluate('''g=>{
              const cells=[...g.children].map(n=>n.getBoundingClientRect());
              return cells.length===18 && cells.every((r,i)=>r.x===cells[i%3].x && r.width>0 && r.right<=g.getBoundingClientRect().right+1)
            }''')
            card.locator('.profit-sim summary').click()
            assert card.locator('.volume label input:visible').count() == 5
            assert card.locator('input[title]').count() == 15
        frame.locator('#cancel').click();click('健康检查');click('探测')
        assert frame.locator('#fields select').input_value()=='second'
        print('PASS: discovered, saved, three pricing modes, probe selection')
        browser.close()


if __name__ == '__main__':
    check()
