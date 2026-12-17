"""Run one public admission controller and two private LiteLLM workers."""
import asyncio
import contextlib
import hmac
import json
import os
import signal
import socket
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import yaml
from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, web

from . import group, inventory, private, render
from .ledger import Ledger, affinity, blocked

from .meter import counts, request_mode

FIELDS = set('model messages speed service_tier stream temperature top_p max_tokens max_completion_tokens stop tools tool_choice parallel_tool_calls response_format frequency_penalty presence_penalty seed reasoning_effort logprobs top_logprobs'.split())


def prepare(data):
    if (not isinstance(data, dict) or data.keys() - FIELDS or not isinstance(data.get('model'), str)
            or not isinstance(data.get('messages'), list) or not data['messages']
            or type(data.get('stream', False)) is not bool
            or ('max_tokens' in data and 'max_completion_tokens' in data)):
        raise web.HTTPBadRequest(text='Invalid chat request')
    if 'max_completion_tokens' not in data:
        data.setdefault('max_tokens', 1024)
    limit = data.get('max_completion_tokens', data.get('max_tokens'))
    if type(limit) is not int or not 0 < limit <= 10**7:
        raise web.HTTPBadRequest(text='Invalid output limit')
    if data.get('stream'):
        data['stream_options'] = {'include_usage': True}
    request_mode(data)
    return len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()), limit


def usage(data):
    return counts(data.get('usage'), chat=True)


@dataclass(eq=False)
class Generation:
    raw: bytes
    rows: list
    url: str
    proc: asyncio.subprocess.Process
    config: Path
    requests: int = 0


class Supervisor:
    def __init__(self, state, key, encryption, signing=None):
        if not key:
            raise ValueError('master key required')
        self.state, self.key, self.encryption, self.signing = state, key, encryption, signing
        state.mkdir(parents=True, exist_ok=True)
        self.source = state / 'managed.json'
        self.ledger = Ledger(state / 'runtime.sqlite3')
        self.active = None
        self.generations = set()
        self.auth = {'Authorization': 'Bearer ' + key}

    async def stop(self, gen):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(gen.proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(gen.proc.wait(), 15)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(gen.proc.pid, signal.SIGKILL)
            await gen.proc.wait()
        gen.config.unlink(missing_ok=True)
        self.generations.discard(gen)

    async def stage(self, raw, rows):
        doc, variables = render(rows, self.encryption)
        with tempfile.NamedTemporaryFile(dir=self.directory, suffix='.yaml', delete=False) as f:
            f.write(yaml.safe_dump(doc).encode())
            config = Path(f.name)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'SSL_CERT_FILE') if k in os.environ}
        env.update(variables, LITELLM_MASTER_KEY=self.key, LITELLM_LOCAL_MODEL_COST_MAP='True')
        try:
            proc = await asyncio.create_subprocess_exec('litellm', '--host', '127.0.0.1', '--port', str(port),
                '--num_workers', '2', '--config', str(config), start_new_session=True, env=env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except BaseException:
            config.unlink(missing_ok=True)
            raise
        del env, variables
        gen = Generation(raw, rows, f'http://127.0.0.1:{port}', proc, config)
        self.generations.add(gen)
        expected = {private(row) for row in rows}
        for _ in range(120):
            if proc.returncode is not None or self.source.read_bytes() != raw:
                return
            try:
                async with self.client.get(gen.url + '/v1/models', headers=self.auth, timeout=2,
                                           allow_redirects=False) as resp:
                    if resp.status == 200 and expected == {m['id'] for m in (await resp.json())['data']}:
                        if proc.returncode is None and self.source.read_bytes() == raw:
                            self.active = gen
                        return
            except (ClientError, TimeoutError, ValueError, KeyError):
                pass
            await asyncio.sleep(1)

    async def watch(self):
        while True:
            try:
                raw = self.source.read_bytes() if self.source.is_file() else b'[]'
                if not self.active or self.active.raw != raw or self.active.proc.returncode is not None:
                    self.active = None
                    rows = inventory(raw)
                    # A second two-worker generation can exceed the production memory cap.
                    # Reject new requests during reload, but drain in-flight streams first.
                    if rows and not any(g.requests for g in self.generations):
                        for old in list(self.generations):
                            await self.stop(old)
                        if self.source.read_bytes() == raw:
                            await self.stage(raw, rows)
            except Exception as exc:
                self.active = None
                print('managed inventory unavailable:', type(exc).__name__, flush=True)
            for g in list(self.generations):
                if g is not self.active and not g.requests:
                    await self.stop(g)
            await asyncio.sleep(1)

    def current(self):
        gen = self.active
        try:
            if gen and gen.proc.returncode is None and gen.raw == self.source.read_bytes():
                denied = blocked(self.state)
                denied.update(r['id'] for r in gen.rows if r['key_id'] in denied or
                              (r['purpose'] == 'distill' and not r['allow_batch']))
                return gen, denied
        except (OSError, ValueError):
            pass
        raise web.HTTPServiceUnavailable(text='Inventory unavailable')

    async def forward(self, req):
        from . import messages
        if req.path == '/health/liveliness':
            return web.json_response({'alive': True})
        if req.path == '/health/readiness':
            self.current()
            return web.json_response({'ready': True})
        native = req.path == '/v1/messages'
        token = req.headers.get('Authorization', '')
        if native and not token:
            token = 'Bearer ' + req.headers.get('x-api-key', '')
        if not hmac.compare_digest(token.encode(), self.auth['Authorization'].encode()):
            raise web.HTTPUnauthorized()
        headers = self.auth.copy()
        if native:
            for name in ('anthropic-version', 'anthropic-beta'):
                if name in req.headers:
                    headers[name] = req.headers[name]
        gen, denied = self.current()
        if req.path == '/v1/models':
            names = sorted({group(r) for r in gen.rows if r['id'] not in denied and
                            (r['expires_at'] is None or r['expires_at'] > time.time())})
            return web.json_response({'object': 'list', 'data': [{'id': n, 'object': 'model'} for n in names]})
        try:
            data = await req.json()
            prompt, limit = messages.prepare(data) if native else prepare(data)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid JSON') from None
        model = data['model']
        session = affinity(req.headers, self.signing)
        tried = set()
        for _ in range(3):
            gen, denied = self.current()
            rows = [r for r in gen.rows if group(r) == model and (not native or r['api_format'] == 'anthropic')]
            if not rows:
                raise web.HTTPNotFound()
            reservation = self.ledger.reserve(rows, model, denied | tried, session, prompt, limit,
                                              time.time(), mode=request_mode(data))
            if not reservation:
                if tried:
                    break
                raise web.HTTPTooManyRequests(text='No available capacity')
            row, ticket = reservation
            tried.add(row['id'])
            gen.requests += 1
            actual, status, committed = None, 'failed', False
            try:
                timeout = ClientTimeout(total=95 if row['tier'] == 'official' else 35, sock_connect=5)
                if data.get('stream') and row['purpose'] == 'distill' and row.get('resource') == 'Provider C':
                    timeout = ClientTimeout(total=None, connect=10, sock_connect=5, sock_read=300)
                path = '/v1/messages' if native else '/v1/chat/completions'
                async with self.client.post(gen.url + path, headers=headers,
                        json=dict(data, model=private(row)), timeout=timeout, allow_redirects=False) as upstream:
                    if upstream.status in (408, 504):
                        raise web.HTTPGatewayTimeout()
                    if upstream.status != 200:
                        if upstream.status in (400, 422):
                            status = 'rejected'
                            raise web.HTTPBadRequest(text='Upstream rejected request')
                        continue
                    if not data.get('stream'):
                        body = await upstream.json()
                        actual = messages.usage(body.get('usage') or {}) if native else usage(body)
                        body['model'] = model
                        status = 'ok'
                        return web.json_response(body)
                    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
                    if native:
                        async for chunk, done, totals in messages.events(upstream.content, model):
                            if not committed:
                                committed = True
                                await response.prepare(req)
                            if done:
                                actual = totals
                            await response.write(chunk)
                            if done:
                                await response.write_eof()
                                status = 'ok'
                                return response
                        raise ValueError('Incomplete Messages stream')
                    async for line in upstream.content:
                        if not line.startswith(b'data:'):
                            continue
                        payload = line[5:].strip()
                        if payload == b'[DONE]':
                            if not committed:
                                break
                            await response.write(b'data: [DONE]\n\n')
                            await response.write_eof()
                            status = 'ok'
                            return response
                        event = json.loads(payload)
                        if 'error' in event:
                            break
                        actual = usage(event) or actual
                        event['model'] = model
                        if not committed:
                            committed = True
                            await response.prepare(req)
                        await response.write(b'data: ' + json.dumps(event).encode() + b'\n\n')
            except TimeoutError:
                if not committed:
                    raise web.HTTPGatewayTimeout() from None
            except (ClientError, ValueError, AttributeError, TypeError):
                pass
            finally:
                gen.requests -= 1
                self.ledger.finish(row, ticket, actual, status, time.time())
            if committed:
                response.force_close()
                return response
        raise web.HTTPBadGateway(text='No healthy deployment')

    async def lifecycle(self, app):
        with tempfile.TemporaryDirectory(prefix='managed-workers-') as self.directory:
            async with ClientSession(cookie_jar=DummyCookieJar(), read_bufsize=1024*1024) as self.client:
                watcher = asyncio.create_task(self.watch())
                try:
                    yield
                finally:
                    watcher.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await watcher
                    await asyncio.gather(*(self.stop(g) for g in list(self.generations)))
                    self.ledger.db.close()


if __name__ == '__main__':
    supervisor = Supervisor(Path(os.getenv('SUPPLY_STATE', '/supply/state')), os.environ['LITELLM_MASTER_KEY'],
                            os.environ['SUPPLY_ENCRYPTION_KEY'], os.getenv('SUPPLY_AFFINITY_SECRET'))
    app = web.Application(client_max_size=16*1024*1024)
    app.cleanup_ctx.append(supervisor.lifecycle)
    app.router.add_get('/health/liveliness', supervisor.forward)
    app.router.add_post('/v1/messages', supervisor.forward)
    app.router.add_get('/health/readiness', supervisor.forward)
    app.router.add_get('/v1/models', supervisor.forward)
    app.router.add_post('/v1/chat/completions', supervisor.forward)
    web.run_app(app, host='0.0.0.0', port=4000, access_log=None, handler_cancellation=True)
