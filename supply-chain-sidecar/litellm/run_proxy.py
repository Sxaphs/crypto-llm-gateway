"""Supervise immutable, multi-worker LiteLLM generations; pin each HTTP stream to one."""
import asyncio
import contextlib
import hashlib
import os
import signal
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, web
from multidict import CIMultiDict
from yarl import URL
import yaml

CONFIG = Path(os.environ.get('SUPPLY_CONFIG', '/supply/litellm/config.yaml'))
KEY = os.environ['LITELLM_MASTER_KEY']
WORKERS = max(2, int(os.getenv('LITELLM_NUM_WORKERS', '2')))


def install_stream_gate():
    """Extend the pinned router's first-chunk check, inside the deployment attempt.

    Raising here lets LiteLLM alone own retries, ACLs, cooldown and accounting.
    There is no second HTTP request to the proxy or replay of a committed stream.
    """
    from contextvars import ContextVar
    from litellm.exceptions import Timeout
    from litellm.integrations.custom_logger import CustomLogger
    from litellm.router_rust.invoke import streaming

    deadline = ContextVar('supply_content_deadline', default=None)

    class Gate(CustomLogger):
        async def async_pre_call_deployment_hook(self, kwargs, call_type=None):
            if kwargs.get('stream'):
                deadline.set(asyncio.get_running_loop().time() + 5)

    async def first_content(stream):
        rest = stream.__aiter__()
        prefix = []

        async def remaining():
            for item in prefix[1:]:
                yield item
            async for item in rest:
                yield item

        try:
            async with asyncio.timeout_at(deadline.get() or asyncio.get_running_loop().time() + 5):
                async for chunk in rest:
                    prefix.append(chunk)
                    if any(streaming._delta_has_content(c.delta) or c.finish_reason is not None
                           or getattr(c.delta, 'refusal', None) for c in chunk.choices):
                        break
                    if len(prefix) >= 256:
                        raise ValueError('Excessive empty stream prelude')
        except BaseException as exc:
            await stream.aclose()
            if isinstance(exc, TimeoutError):
                raise Timeout(message='First content deadline exceeded', model=stream.model,
                              llm_provider=stream.custom_llm_provider or '') from None
            if isinstance(exc, streaming.MidStreamFallbackError):
                raise streaming._mid_stream_retry_trigger(exc) from exc
            raise
        return streaming._FirstChunk(chunk=prefix[0] if prefix else None, rest=remaining())

    streaming._aread_first_chunk = first_content
    return Gate()


if __name__ == 'supply_stream_gate':  # loaded in each LiteLLM worker, not the supervisor
    gate = install_stream_gate()


def headers(source):
    omit = {'host', 'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
            'te', 'trailer', 'transfer-encoding', 'upgrade'}
    for item in source.getall('Connection', []):
        omit.update(k.strip().lower() for k in item.split(','))
    return CIMultiDict((k, v) for k, v in source.items() if k.lower() not in omit)


@dataclass(eq=False)
class Generation:
    url: str
    proc: asyncio.subprocess.Process
    digest: str
    snapshot: Path
    requests: int = 0


class Supervisor:
    def __init__(self):
        self.active = None
        self.generations = set()

    async def stop(self, gen):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(gen.proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(gen.proc.wait(), 15)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(gen.proc.pid, signal.SIGKILL)
            await gen.proc.wait()
        gen.snapshot.unlink(missing_ok=True)
        self.generations.discard(gen)

    async def stage(self, raw, digest, models):
        doc = yaml.safe_load(raw)
        doc.setdefault('litellm_settings', {}).setdefault('callbacks', []).append('supply_stream_gate.gate')
        with tempfile.NamedTemporaryFile(dir=self.worker_dir, suffix='.yaml', delete=False) as f:
            f.write(yaml.safe_dump(doc).encode())
            name = Path(f.name)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        try:
            proc = await asyncio.create_subprocess_exec('litellm', '--host', '127.0.0.1', '--port', str(port),
                '--num_workers', str(WORKERS), '--config', str(name), start_new_session=True)
        except BaseException:
            name.unlink(missing_ok=True)
            raise
        gen = Generation(f'http://127.0.0.1:{port}', proc, digest, name)
        self.generations.add(gen)
        try:
            for _ in range(120):
                if proc.returncode is not None or CONFIG.read_bytes() != raw:
                    return
                try:
                    async with self.client.get(gen.url + '/v1/models', timeout=2,
                            headers={'Authorization': 'Bearer ' + KEY}) as resp:
                        if resp.status == 200 and models <= {x['id'] for x in (await resp.json())['data']}:
                            if CONFIG.read_bytes() == raw:
                                self.active = gen
                                print('supply proxy activated', digest[:12], flush=True)
                            return
                except (ClientError, TimeoutError, ValueError, KeyError):
                    pass
                await asyncio.sleep(1)
        finally:
            if self.active is not gen:
                await self.stop(gen)

    async def watch(self):
        seen = None
        pending = None
        while True:
            try:
                raw = CONFIG.read_bytes() if CONFIG.is_file() else b''
                digest = hashlib.sha256(raw).hexdigest()
                if self.active and self.active.proc.returncode is not None:
                    self.active = None
                    seen = None
                if digest != seen:
                    seen = digest
                    doc = yaml.safe_load(raw) or {}
                    entries = doc.get('model_list')
                    if entries == [] or not raw:
                        self.active = None
                        print('supply proxy closed: no inventory', flush=True)
                    elif entries:
                        if doc.get('general_settings', {}).get('master_key') != 'os.environ/LITELLM_MASTER_KEY':
                            raise ValueError('master key reference required')
                        models = {x['model_name'] for x in entries}
                        if pending:
                            await pending
                        pending = asyncio.create_task(self.stage(raw, digest, models))
                        self.pending = pending
                if pending and pending.done():
                    task, pending = pending, None
                    self.pending = None
                    task.result()
                # A staging generation belongs to its task until it finishes.
                if pending is None:
                    for g in list(self.generations):
                        if g is not self.active and not g.requests:
                            await self.stop(g)
            except Exception as exc:
                print('supply proxy rejected config:', type(exc).__name__, flush=True)
            await asyncio.sleep(.3)

    async def forward(self, req):
        gen = self.active
        if req.path == '/health/readiness':
            return web.json_response({'ready': gen is not None}, status=200 if gen else 503)
        if gen is None or gen.proc.returncode is not None:
            raise web.HTTPServiceUnavailable(text='No ready supply routes')
        gen.requests += 1
        try:
            async with self.client.request(req.method, URL(gen.url + req.raw_path, encoded=True),
                    headers=headers(req.headers), data=req.content if req.can_read_body else None,
                    allow_redirects=False) as upstream:
                response = web.StreamResponse(status=upstream.status, headers=headers(upstream.headers))
                await response.prepare(req)
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                await response.write_eof()
                return response
        except ClientError:
            raise web.HTTPBadGateway(text='Supply generation unavailable')
        finally:
            gen.requests -= 1

    async def lifecycle(self, app):
        async with ClientSession(auto_decompress=False, cookie_jar=DummyCookieJar(),
                timeout=ClientTimeout(total=None, sock_connect=5)) as self.client:
            self.pending = None
            watcher = asyncio.create_task(self.watch())
            try:
                yield
            finally:
                for task in (watcher, self.pending):
                    if task:
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                await asyncio.gather(*(self.stop(g) for g in list(self.generations)))


if __name__ == '__main__':
    supervisor = Supervisor()
    app = web.Application()
    app.cleanup_ctx.append(supervisor.lifecycle)
    app.router.add_route('*', '/{path:.*}', supervisor.forward)
    with tempfile.TemporaryDirectory(prefix='supply-workers-') as supervisor.worker_dir:
        (Path(supervisor.worker_dir) / 'supply_stream_gate.py').symlink_to(Path(__file__).resolve())
        web.run_app(app, host='0.0.0.0', port=4000, access_log=None, handler_cancellation=True)
