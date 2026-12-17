from pathlib import Path
import shutil
import subprocess

import pytest


def test_pricing_editor_offline():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for manager JavaScript')
    html = (Path(__file__).parents[1] / 'manager/index.html').read_text(encoding='utf8')
    script = html.split('<script>')[1].split('</script>')[0]
    # Use an in-memory DOM and replace the transport; no browser or server required.
    harness = r'''
const assert=require('node:assert/strict');
class Element {
 constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.value='';this.style={}}
 get valueAsNumber(){return this.value===''?NaN:Number(this.value)}
 append(...nodes){this.children.push(...nodes)}
 prepend(n){this.children.unshift(n)}
 add(n){this.append(n)}
 setAttribute(k,v){this[k]=v}
 replaceChildren(...nodes){this.children=nodes}
 remove(){}
 close(){}
 showModal(){}
}
const nodes={},document={querySelector:s=>nodes[s]??=new Element('div'),createElement:t=>new Element(t),createElementNS:(_,t)=>new Element(t)};
const window={addEventListener(){}},location={href:'offline'},Option=class{constructor(text,value){Object.assign(this,{text,value})}};
'''
    checks = r'''
const purchase={input:2,output:4,write_5m:3,write_1h:6,cache_read:0.2};
const standard={purchase,sale:{...purchase,input:1}};
const source={name:'来源',price_plans:{alpha:{standard}}};
const target={id:7,name:'目标',models:['alpha'],price_plans:{},purpose:'coding',tier:'official',enabled:true,allow_probe:false,allow_batch:false};
data={keys:[source,target]};
let sent;run=(path,method,body)=>sent={path,method,body};
const all=n=>[n,...(n.children||[]).flatMap(all)];
const get=text=>all(fields).find(n=>n.textContent===text||n['aria-label']===text);
const click=t=>get(t).onclick();
const save=()=>$('#editor').onsubmit({preventDefault(){}});
keyForm(target);get('方案来源').value='0';click('添加方案');
assert.match(all(fields).find(n=>n.tagName==='OUTPUT').textContent,/亏损.*毛利润 \$-1.00/);
click('按采购价向上取两位');click('添加快速');click('添加批量');
get('快速输入销售').value='5';get('标准输入模拟量').value='20';save();
assert.equal(sent.path,'keys/7');assert.equal(sent.method,'PATCH');
const plan=sent.body.price_plans.alpha;
assert.deepEqual(plan.standard,{purchase,sale:purchase});
assert.equal(plan.fast.sale.input,5);assert.deepEqual(plan.batch,plan.standard);assert.equal(standard.sale.input,1);
target.price_plans=sent.body.price_plans;keyForm(target);assert.equal(get('快速输入销售').valueAsNumber,5);
click('移除方案');save();assert.deepEqual(sent.body.price_plans,{});
const counts={input:1,output:5,write_5m:2,write_1h:1,cache_read:6};
assert.equal(hitRate(counts),'60.00%');assert.equal(hitRate({}),'—');
assert.match(simulate(standard,counts),/采购 \$0.0000352 · 销售 \$0.0000342/);
const cells=profitCells({...counts,purchase_nano:2e9,sale_nano:1e9});
assert.equal(cells[2].textContent,'亏损 $1.00');assert.equal(cells[3],'60.00%');
'''
    program = harness + script.replace('\nrender();\n})();', '\n' + checks + '\n})();')
    assert checks in program
    subprocess.run([node, '-'], input=program, encoding='utf8', check=True)
