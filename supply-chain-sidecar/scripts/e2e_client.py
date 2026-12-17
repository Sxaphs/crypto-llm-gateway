"""Execute inside the isolated controller. Return observations, never raw payloads."""
import json
import os
import sys
import time
import httpx

op, *args = sys.argv[1:]
mock = 'http://mock-upstream:8000'
proxy = 'http://litellm:4000'
with httpx.Client(trust_env=False, timeout=80) as client:
    if op == 'request':
        model, marker = args
        start = time.monotonic()
        with client.stream('POST', proxy+'/v1/chat/completions', headers={'Authorization': 'Bearer '+os.environ['LITELLM_MASTER_KEY']},
                           json={'model': model, 'messages': [{'role':'user','content':marker}], 'stream':True}) as r:
            text, done, first, error = '', False, None, False
            sse = r.headers.get('content-type','').startswith('text/event-stream')
            if sse:
                for line in r.iter_lines():
                    if not line.startswith('data:'):
                        continue
                    data = line[5:].strip()
                    if data == '[DONE]':
                        done = True
                        break
                    obj = json.loads(data)
                    error |= bool(obj.get('error'))
                    for choice in obj.get('choices', []):
                        token = (choice.get('delta') or {}).get('content')
                        if token:
                            first = first if first is not None else round(time.monotonic()-start, 3)
                            text += token
            result = {'status':r.status_code,'sse':sse,'done':done,'valid':text == 'mock-ok','error':error,'first':first}
    elif op == 'mock_timing':
        model, = args
        start = time.monotonic(); role = content = None
        with client.stream('POST', mock+'/v1/chat/completions', json={'model':model,'messages':[{'role':'user','content':'fixture timing'}],'stream':True}) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.startswith('data:') or line[5:].strip()=='[DONE]': continue
                for choice in json.loads(line[5:]).get('choices',[]):
                    delta = choice.get('delta') or {}
                    elapsed = time.monotonic()-start
                    if role is None and delta.get('role') and not delta.get('content'): role=elapsed
                    if content is None and delta.get('content'): content=elapsed
        result={'role':role,'content':content}
    elif op == 'models':
        r = client.get(proxy+'/v1/models',headers={'Authorization':'Bearer '+os.environ['LITELLM_MASTER_KEY']})
        result = sorted(x['id'] for x in r.json()['data']) if r.is_success else []
    elif op == 'mode':
        r = client.post(mock+'/admin/mode',json={'target':args[0],'mode':args[1]}); r.raise_for_status(); result = True
    elif op == 'stats':
        r = client.get(mock+'/admin/stats'); r.raise_for_status(); result = r.json()
    else:
        raise ValueError('unknown operation')
print(json.dumps(result))
