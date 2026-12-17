"""Anthropic Messages wire format; no conversion through Chat Completions."""
import json

from aiohttp import web

from .meter import counts, request_mode

FIELDS = set('model messages speed system max_tokens stream stop_sequences temperature top_p top_k tools tool_choice cache_control thinking output_config service_tier metadata container context_management'.split())


def prepare(data):
    if (not isinstance(data, dict) or data.keys() - FIELDS or not isinstance(data.get('model'), str)
            or not isinstance(data.get('messages'), list) or not data['messages']
            or type(data.get('stream', False)) is not bool or type(data.get('max_tokens')) is not int
            or not 0 < data['max_tokens'] <= 10**7 or not isinstance(data.get('metadata', {}), dict)
            or data.get('metadata', {}).keys() - {'user_id'}):
        raise web.HTTPBadRequest(text='Invalid Messages request')
    request_mode(data)
    return len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()), data['max_tokens']


def usage(info):
    return counts(info)


async def events(content, model):
    """Preserve native event names, content blocks and cumulative message_delta usage."""
    parts, name, info = [], b'', {}
    async for line in content:
        line = line.rstrip(b'\r\n')
        if line.startswith(b'event:'):
            name = line[6:].strip()
        elif line.startswith(b'data:'):
            parts.append(line[5:].lstrip())
        elif not line and parts:
            event = json.loads(b'\n'.join(parts))
            kind = event.get('type')
            if not isinstance(kind, str) or (name and name != kind.encode()) or 'error' in event:
                raise ValueError('Invalid Messages stream')
            if kind == 'message_start':
                message = event.get('message')
                message['model'] = model
                info.update(message.get('usage') or {})
            elif kind == 'message_delta':
                info.update(event.get('usage') or {})
            if 'model' in event:
                event['model'] = model
            wire = b'event: ' + kind.encode() + b'\ndata: ' + json.dumps(event).encode() + b'\n\n'
            yield wire, kind == 'message_stop', usage(info)
            parts, name = [], b''
