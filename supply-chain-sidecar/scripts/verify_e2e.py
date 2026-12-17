"""Host-side runner: no SDK dependencies, production Compose file or env files."""
import datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
SERVICES = {'supply-controller', 'mock-upstream', 'litellm', 'supply-redis'}


def main():
    project = 'supply-e2e-' + secrets.token_hex(7)
    report = {'project': project, 'utc': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'checks': {}}
    phase = 'prepare isolated inputs'
    passed = False
    with tempfile.TemporaryDirectory(dir=HERE, prefix='.run-') as tmp:
        root = Path(tmp)
        side = root / SRC.name
        side.mkdir()
        empty = root / 'empty.env'
        empty.touch()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'APPDATA', 'PATHEXT', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMDATA', 'HOMEDRIVE', 'HOMEPATH'}}
        env.update(COMPOSE_DISABLE_ENV_FILE='1', LITELLM_MASTER_KEY='sk-' + secrets.token_hex(24),
                   SUPPLY_REDIS_PASSWORD=secrets.token_hex(24), DOCKER_CLI_HINTS='false')
        dc = ['docker', 'compose', '-p', project, '--env-file', str(empty), '--project-directory', str(root),
              '-f', str(side / 'docker-compose.supply.yml'), '-f', str(HERE / 'e2e.override.yml'), '--profile', 'test']

        def run(args, stdin=None, timeout=180):
            proc = subprocess.run(args, input=stdin, capture_output=True, cwd=root, env=env, timeout=timeout)
            if proc.returncode:
                # Never copy command arguments, payloads, raw subprocess output or environments into reports.
                import re
                errors = re.findall(rb'\b[A-Za-z]{2,40}(?:Error|Exception)\b', proc.stderr)
                raise RuntimeError('command exit ' + str(proc.returncode) + ': ' + ','.join(sorted({x.decode() for x in errors})))
            return proc.stdout

        def compose(*args, **kwargs):
            return run(dc + list(args), **kwargs)

        def check(name, condition):
            if not condition:
                raise ValueError(name)
            report['checks'][name] = 'pass'

        started = False
        try:
            for pat in ('Dockerfile', '.dockerignore', 'pyproject.toml', 'uv.lock', 'docker-compose.supply.yml',
                        'controller/**/*.py', 'litellm/**/*.py', 'tests/**/*.py', 'mock/**/*.py'):
                for src in SRC.glob(pat):
                    dest = side / src.relative_to(SRC)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)
            for folder in ('state', 'configs', 'litellm'):
                (side / folder).mkdir(exist_ok=True)
            (root / '1205报价表.xlsx').touch()
            shutil.copyfile(HERE / 'suppliers.fixture.json', side / 'configs/suppliers.yaml')
            phase = 'isolation preflight'
            cfg = json.loads(compose('config', '--format', 'json'))
            check('exactly four services', set(cfg['services']) == SERVICES)
            check('private network', all(v.get('internal') and not v.get('external') and v['name'] == project + '_' + k for k,v in cfg['networks'].items()))
            check('project volumes', all(not v.get('external') and v['name'].startswith(project + '_') for v in cfg['volumes'].values()))
            check('only LiteLLM bridges the two private networks', set(cfg['networks']) == {'supply','internal'} and all(set(svc['networks']) == ({'supply','internal'} if name == 'litellm' else {'supply'}) for name,svc in cfg['services'].items()))
            for svc in cfg['services'].values():
                check_ok = not any(svc.get(x) for x in ('ports', 'network_mode', 'privileged', 'env_file', 'container_name'))
                if not check_ok or not set(svc['networks']) or not set(svc['networks']) <= set(cfg['networks']):
                    raise ValueError('unsafe service')
                for mount in svc.get('volumes', []):
                    if mount['type'] == 'bind' and not Path(mount['source']).resolve().is_relative_to(root):
                        raise ValueError('unsafe bind')
            image = cfg['services']['litellm']['image']
            check('official LiteLLM pinned by digest', image.startswith('ghcr.io/berriai/litellm:') and '@sha256:' in image)
            report['litellm_image'] = image
            phase = 'build and start mock/controller/redis'
            started = True
            compose('up', '-d', '--build', 'mock-upstream', 'supply-redis', 'supply-controller', timeout=900)
            def controller(*cmd, **kw):
                return compose('exec', '-T', 'supply-controller', *cmd, **kw)
            phase = 'generate merged workbook'
            controller('python', 'tests/fixtures/make_workbook.py', '/tmp/test.xlsx')
            (root / '1205报价表.xlsx').write_bytes(controller('python', '-c', "import sys;sys.stdout.buffer.write(open('/tmp/test.xlsx','rb').read())"))
            from e2e_cases import verify
            phase = 'functional tests'
            verify(side, controller, compose, check, report)
            passed = True
        except Exception as exc:
            report['failure'] = {'stage': phase, 'type': type(exc).__name__}
            if isinstance(exc, (ValueError, RuntimeError)) and len(str(exc)) < 120:
                report['failure']['check'] = str(exc)
        finally:
            if started:
                try:
                    compose('down', '-v', '--rmi', 'local', '--timeout', '8', timeout=180)
                    check('project cleanup', not run(['docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project='+project]).strip())
                except Exception:
                    report['cleanup_failed'] = True
                    passed = False
    report['status'] = 'PASS' if passed else 'FAIL'
    data = json.dumps(report, indent=2, ensure_ascii=False)
    (HERE / 'verify_e2e.report.json').write_text(data + '\n', encoding='utf-8')
    print(data)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
