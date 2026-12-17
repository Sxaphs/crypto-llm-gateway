"""Isolated test profile only. Single uvicorn worker, no access log; no bodies retained."""
import asyncio
import json
from collections import Counter
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
GROUPS = ('claude-of-', 'cl-cc1-', 'cl-cc-')
MODELS = ('claude-sonnet-4-5', 'claude-haiku-4-5', 'gemini-2.5-flash', 'gpt-4', 'gpt-4o')
modes = {}
calls = Counter()
alerts = 0


class Switch(BaseModel):
    target: str
    mode: Literal['ok', '429', '502', 'slow', 'micro', 'bad_json']


@app.post('/admin/mode')
def mode(s: Switch):
    allowed = set(GROUPS) | set(MODELS) | {g + m for g in GROUPS for m in MODELS}
    if s.target not in allowed:
        raise HTTPException(400, 'unknown target')
    modes[s.target] = s.mode
    return {'ok': True}


@app.get('/admin/stats')
async def stats():
    return {'calls': dict(calls), 'modes': dict(modes), 'alerts': alerts}


@app.post('/admin/reset')
async def reset():
    global alerts
    modes.clear()
    calls.clear()
    alerts = 0
    return {'ok': True}


@app.post('/webhook')
async def webhook():
    global alerts
    alerts += 1
    return {'ok': True, 'code': 0}


@app.get('/v1/models')
async def models():
    return {'object': 'list', 'data': [{'id': m, 'object': 'model', 'owned_by': 'fixture'} for m in MODELS]}


@app.post('/v1beta/models/{model}:generateContent')
@app.post('/v1/models/{model}:generateContent')
@app.post('/v1/messages')
@app.post('/v1/chat/completions')
async def complete(request: Request):
    data = await request.json()
    model = request.path_params.get('model', data.get('model', ''))
    group = next((g for g in GROUPS if model.startswith(g)), '')
    if model.removeprefix(group) not in MODELS:
        raise HTTPException(404, 'unknown model')
    calls[model] += 1
    selected = modes.get(model, modes.get(group, 'ok'))
    if selected in ('429', '502'):
        raise HTTPException(int(selected), 'synthetic fault')
    chat_stream = data.get('stream') and request.url.path.endswith('/chat/completions')
    if selected == 'slow' and not chat_stream:
        await asyncio.sleep(6)
    prompt = data.get('messages', [{}])[-1].get('content', '')
    gemini = 'model' in request.path_params
    if gemini:
        prompt = data['contents'][-1]['parts']
    if isinstance(prompt, list):
        prompt = ''.join(b.get('text', '') for b in prompt if isinstance(b, dict))
    answer = (json.dumps({'sum': 42}) if '17 plus 25' in prompt else
              json.dumps({'rev': 'emil'}) if 'reverse of lime' in prompt else 'mock-ok')
    if selected == 'bad_json' or (selected == 'micro' and group == 'cl-cc-'):
        answer = '{broken'
    # Fixed padded canaries have ~280 tokens; reported usage, not real hidden text.
    tokens = 392 if selected == 'micro' else 280
    if gemini:
        return {'candidates': [{'content': {'role': 'model', 'parts': [{'text': answer}]}, 'finishReason': 'STOP'}],
                'usageMetadata': {'promptTokenCount': tokens, 'candidatesTokenCount': 5, 'totalTokenCount': tokens + 5}}
    if chat_stream:
        from fastapi.responses import StreamingResponse

        def event(delta, finish=None):
            chunk = {'id': 'chatcmpl-mock', 'object': 'chat.completion.chunk', 'created': 1, 'model': model,
                     'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
            return 'data: ' + json.dumps(chunk) + '\n\n'

        async def chunks():
            yield event({'role': 'assistant', 'content': ''})
            if selected == 'slow':
                for _ in range(6):
                    await asyncio.sleep(1)
                    yield ': keep-alive\n\n'  # A live connection is not model output.
            elif group == 'claude-of-':
                await asyncio.sleep(.2)
            yield event({'content': answer})
            yield event({}, 'stop')
            yield 'data: [DONE]\n\n'
        return StreamingResponse(chunks(), media_type='text/event-stream')
    if request.url.path.endswith('/messages'):
        return {'id': 'msg_mock', 'type': 'message', 'model': model, 'role': 'assistant',
                'content': [{'type': 'text', 'text': answer}], 'stop_reason': 'end_turn',
                'usage': {'input_tokens': tokens, 'output_tokens': 5}}
    return {'id': 'chatcmpl-mock', 'object': 'chat.completion', 'created': 1, 'model': model,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': answer}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': tokens, 'completion_tokens': 5, 'total_tokens': tokens + 5}}
