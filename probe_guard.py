"""Local acceptance guard. Persist measurements only, never raw responses."""
import asyncio
import json
import math
from pathlib import Path
from urllib.parse import urlsplit
import local_probe as probe

ROOT = Path(__file__).resolve().parent / '.probe-run'


class Guard:
    def __init__(self, args):
        self.args = args
        code = args.key_var == 'KEY_CODE'
        if code and not args.skip_batch:
            raise SystemExit('KEY_CODE requires --skip-batch')
        fields = {}
        for line in Path(args.env_file).read_text(encoding='utf-8-sig').splitlines():
            k, _, v = line.strip().removeprefix('export ').partition('=')
            if k.strip() in ('UPSTREAM_BASE_URL', args.key_var):
                fields[k.strip()] = v.strip().strip('"\'')
        self.base, self.key = fields['UPSTREAM_BASE_URL'], fields[args.key_var]
        parsed = urlsplit(self.base)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or not self.key:
            raise SystemExit('Invalid local configuration')
        self.round = (1 if args.protocol == 'anthropic' else 2) if code else {6:3,15:4,8:5}[args.concurrency]
        ROOT.mkdir(exist_ok=True)
        self.path = ROOT / f'r{self.round}.json'
        self.origin = ROOT / ('coding.start' if code else 'distill.start')
        self.data = {'round':self.round,'events':[], 'stop':None}
        self.lock = asyncio.Lock()
        self.sent = 0
        self.failed_temp = set()
        self.last = None
        if self.path.exists():
            raise SystemExit('Round already recorded; no duplicate submission')
        if self.round in (2,4,5):
            prev = json.loads((ROOT / ('r1.json' if code else 'r3.json')).read_text())
            if prev['stop'] or not prev.get('finished'):
                raise SystemExit('Prerequisite not passed')
            if not code:
                rows = [x for x in prev['events'] if x['step']=='batch']
                if len(rows)!=24 or sum(x['ok'] for x in rows)<23:
                    raise SystemExit('Round 3 below threshold')
                if self.round==5 and json.loads((ROOT/'r4.json').read_text())['stop']:
                    raise SystemExit('Round 4 breaker')
        self.path.touch(exist_ok=False)
        self.save()

    def save(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.data,indent=2),encoding='utf-8')
        tmp.replace(self.path)

    def suppress(self, *args, **kwargs):
        pass

    async def bill(self, client, base, key):
        async with self.lock:
            val = await probe.fetch_usage_cents(client,base,key)
            if val is None or not math.isfinite(val) or val<0 or (self.last is not None and val < self.last):
                self.data['stop']='billing_unverified'
            else:
                if not self.origin.exists():
                    self.origin.write_text(str(val))
                baseline = float(self.origin.read_text())
                self.last = val
                self.data.setdefault('start',val)
                self.data.update(end=val,spent=round(val-baseline,7))
                if val < baseline or val>=5000 or val-baseline>=800 or (self.round==5 and not self.sent and val-baseline>=600):
                    self.data['stop']='budget'
            self.save()
            if self.data['stop']:
                raise SystemExit('STOP '+self.data['stop'])
            return val

    async def call(self,client,url,headers,protocol,payload):
        content=payload['messages'][0]['content']
        batch=isinstance(content,str) and content.startswith('[req:')
        temp=payload.get('temperature')
        if temp is not None and temp in self.failed_temp:
            return {'ok':False,'status':400}
        if self.data['stop']:
            raise SystemExit('STOP '+self.data['stop'])
        if batch and self.args.skip_batch:
            raise SystemExit('Batch forbidden')
        step=('batch' if batch else 'temp'+str(temp) if temp is not None else 'tool' if 'tools' in payload else 'cache' if isinstance(content,list) or len(content)>500 else 'bare' if self.sent==0 else 'residue')
        self.sent+=1
        before=self.last
        event={'n':self.sent,'step':step}
        r=await probe.call_stream(client,url,headers,protocol,payload)
        u=r.get('usage') or {}
        def numeric(n):return n if type(n) is int and n>=0 else None
        event.update(http=r['status'],ok=r['ok'],ttft=r.get('ttft_ms'),ms=r.get('total_ms'),
            finish=r.get('finish_reason') if r.get('finish_reason') in ('stop','end_turn','tool_use','tool_calls','max_tokens','length','stop_sequence') else None,
            write=numeric(u.get('cache_creation_input_tokens')),read=numeric(u.get('cache_read_input_tokens',(u.get('prompt_tokens_details') or {}).get('cached_tokens'))),
            input=numeric(u.get('input_tokens',u.get('prompt_tokens'))),output=numeric(u.get('output_tokens',u.get('completion_tokens'))),
            thinking=numeric((u.get('output_tokens_details') or {}).get('thinking_tokens',u.get('thinking_tokens'))),summary_chars=len(r.get('thinking','')),chars=len(r.get('text','')))
        if step=='tool':
            try:
                obj=json.loads(r['tool_args']);event['valid']=isinstance(obj.get('query'),str) and type(obj.get('limit')) is int and obj['limit']==5 and r['ok'] and event['finish'] in ('tool_use','tool_calls')
            except Exception:event['valid']=False
        if step=='residue':event['residue']=bool(probe.RESIDUE_PATTERNS.search(r.get('text','')))
        if batch:
            for c in probe.CANARIES:
                if content.endswith(c['prompt']):event['pass']=bool(r['ok'] and c['check'](r['text']))
        if temp is not None and r['status']==400:self.failed_temp.add(temp)
        self.data['events'].append(event)
        if r['status'] in (401,403):self.data['stop']='auth'
        rows=[x for x in self.data['events'] if x['step']=='batch']
        if batch and sum(x['http']==429 for x in rows)>0.15*len(rows):self.data['stop']='rate_limit'
        self.save()
        if not batch:await asyncio.sleep(1.2)
        after=await self.bill(client,self.base,self.key)
        if not batch:event['cents']=round(after-before,7)
        self.save()
        print(json.dumps(event),flush=True)
        return r
