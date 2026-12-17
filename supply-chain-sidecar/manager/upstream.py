"""Explicit, single-request checks. Never pass arbitrary URLs, prompts or response bodies through."""
import ipaddress
import json
import re
import socket

import httpx

from .domain import MODEL


def send(origin, path, headers, payload):
    url = httpx.URL(origin + path)
    host = url.host
    # Use the validated address for the connection, preserving TLS verification and Host.
    address = ipaddress.ip_address(socket.getaddrinfo(host, url.port or 443, type=socket.SOCK_STREAM)[0][4][0])
    if not address.is_global or address.is_multicast:
        raise ValueError('Non-public destination')
    headers['Host'] = url.netloc.decode()
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
        with client.stream('GET' if payload is None else 'POST', url.copy_with(host=str(address)),
                           headers=headers, json=payload, extensions={'sni_hostname': host}) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(65536):
                data.extend(chunk)
                if len(data) > 1048576:
                    raise ValueError('Oversized response')
            return json.loads(data)


def check(supplier, secret, model=None):
    fmt = supplier['api_format']
    prompt = 'Reply OK'
    payload = None
    path = '/v1/models'
    if fmt == 'gemini':
        headers = {'x-goog-api-key': secret}
        path = '/v1beta/models'
        if model:
            path += '/' + model.removeprefix('models/') + ':generateContent'
            payload = {'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'maxOutputTokens': 8}}
    else:
        if fmt == 'anthropic':
            headers = {'x-api-key': secret, 'anthropic-version': '2023-06-01'}
        else:
            headers = {'Authorization': 'Bearer ' + secret}
        if model:
            path = '/v1/messages' if fmt == 'anthropic' else '/v1/chat/completions'
            payload = {'model': model, 'max_tokens': 8, 'messages': [{'role': 'user', 'content': prompt}]}
    data = send(supplier['base_url'], path, headers, payload)
    if not model:
        items = data['models' if fmt == 'gemini' else 'data']
        names = [item['name'].removeprefix('models/') if fmt == 'gemini' else item['id'] for item in items]
        return {'models': sorted({name for name in names if len(name) <= 200 and secret not in name
                                  and re.fullmatch(MODEL, name)})[:256]}
    if fmt == 'gemini':
        text = data['candidates'][0]['content']['parts'][0]['text']
        usage = data.get('usageMetadata', {})
        fields = ('promptTokenCount', 'candidatesTokenCount')
    elif fmt == 'anthropic':
        text = data['content'][0]['text']
        usage = data.get('usage', {})
        fields = ('input_tokens', 'output_tokens')
    else:
        text = data['choices'][0]['message']['content']
        usage = data.get('usage', {})
        fields = ('prompt_tokens', 'completion_tokens')
    if not isinstance(text, str) or text.strip().upper() != 'OK':
        raise ValueError('Unexpected reply')
    counts = [usage.get(field) for field in fields]
    if not all(type(n) is int and 0 <= n <= 10**9 for n in counts):
        return {'input_tokens': None, 'output_tokens': None}
    return dict(zip(('input_tokens', 'output_tokens'), counts))
