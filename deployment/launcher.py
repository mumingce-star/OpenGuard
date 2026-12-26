"""Package-relative TEST_ONLY deployment; no old accounts, ledgers or service reuse."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import importlib.metadata
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from unicodedata import normalize
from urllib.parse import urlsplit
import venv

ROOT = Path(__file__).resolve().parents[1]
APPLICATION = ROOT / 'application'
RUNTIME = ROOT / 'runtime'
if sys.argv[1:2] not in (['scan'], ['bundle'], ['portfolio'], ['verify-bundle'], ['diff-gate']) and os.environ.get('OPENGUARD_PACKAGE_SELFTEST_ROOT'):
    _test_root = Path(os.environ['OPENGUARD_PACKAGE_SELFTEST_ROOT'])
    if not _test_root.is_absolute() or not _test_root.resolve().is_relative_to(RUNTIME / 'self-tests'):
        raise RuntimeError('Self-test storage must be inside this package runtime/self-tests')
    RUNTIME = _test_root
MODEL_NAME = 'qwen3:4b-instruct-2507-q4_K_M'
LOCAL_MODEL_ORIGIN = 'http://127.0.0.1:11434'
DOCKER_MODEL_ORIGIN = 'http://host.docker.internal:11434'
DOCKER_GATEWAY_NETWORKS = tuple(
    ipaddress.ip_network(network) for network in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
)
MODEL_MANIFEST = '0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0'
MODEL_WEIGHT = '85e4a5b7b8ef0e48af0e8658f5aaab9c2324c76c1641493f4d1e25fce54b18b9'
OLLAMA_VERSION = '0.33.3'
BUNDLE_SHA = 'b4d28764503ce135702d948878d8604495fd0addf38c7a070892e93d038c714b'
LICENSE_SHA = 'accfc4d5a588384b29c4817392854afb8f319b4568359ca8d063df8a9bc396b6'
REVISION = '0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b'


@dataclass(frozen=True)
class DeploymentSettings:
    container_mode: bool
    ollama_docker_host: bool
    public_port: int | None = None


def deployment_settings():
    container = os.environ.get('OPENGUARD_CONTAINER_MODE', '0')
    docker_host = os.environ.get('OPENGUARD_OLLAMA_DOCKER_HOST', '0')
    if container not in {'0', '1'}:
        raise RuntimeError('OPENGUARD_CONTAINER_MODE 只允许 0 或 1。')
    if docker_host not in {'0', '1'}:
        raise RuntimeError('OPENGUARD_OLLAMA_DOCKER_HOST 只允许 0 或 1。')
    if container == '0' and docker_host == '1':
        raise RuntimeError('仅在容器模式下可启用 OPENGUARD_OLLAMA_DOCKER_HOST。')
    raw_public_port = os.environ.get('OPENGUARD_PUBLIC_PORT', '')
    public_port = None
    if raw_public_port:
        if container != '1':
            raise RuntimeError('仅在容器模式下可设置 OPENGUARD_PUBLIC_PORT。')
        if not (raw_public_port.isascii() and raw_public_port.isdecimal()):
            raise RuntimeError('OPENGUARD_PUBLIC_PORT 必须为 1–65535 的 ASCII 十进制端口。')
        digits = raw_public_port.lstrip('0')
        public_port = int(digits) if 0 < len(digits) <= 5 else 0
        if not 1 <= public_port <= 65535:
            raise RuntimeError('OPENGUARD_PUBLIC_PORT 必须为 1–65535 的 ASCII 十进制端口。')
    return DeploymentSettings(container == '1', docker_host == '1', public_port)


def validate_listener(host):
    settings = deployment_settings()
    if host != '127.0.0.1' and not (settings.container_mode and host == '0.0.0.0'):
        raise RuntimeError('监听地址仅允许 127.0.0.1；容器模式也允许 0.0.0.0。')


def utc():
    return datetime.now(timezone.utc).isoformat()


def file_hash(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def require_platform():
    if sys.implementation.name != 'cpython' or sys.version_info[:2] != (3, 12):
        raise RuntimeError('需要CPython 3.12；请使用 python3.12 openguard.py ...，不自动改动系统Python。')
    if os.name != 'posix' or platform.system() not in {'Darwin', 'Linux'}:
        raise RuntimeError('支持macOS/Linux；Windows须在WSL2 Linux内运行，不支持原生Windows解释器。')


def private_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise RuntimeError('运行目录必须归当前用户所有且权限为700：' + str(path))
    return path


def _runtime_python_selection():
    settings = deployment_settings()
    candidate = RUNTIME / 'venv/bin/python'
    has_package_venv = candidate.is_file() and os.access(candidate, os.X_OK)
    if has_package_venv and not settings.container_mode:
        return candidate, False
    override = os.environ.get('OPENGUARD_PYTHON')
    if override is not None:
        executable = Path(override)
        if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError('OPENGUARD_PYTHON 必须指向可执行解释器的绝对路径。')
        return executable, True
    return (candidate if has_package_venv else Path(sys.executable)), False


def runtime_python():
    executable, override = _runtime_python_selection()
    if override and not dependency_report(executable)['ready']:
        raise RuntimeError('OPENGUARD_PYTHON 未满足 CPython 3.12 及固定依赖要求。')
    return executable


def pins():
    return dict(line.split('==', 1) for line in (ROOT / 'deployment/requirements.lock').read_text().splitlines()
                if line and not line.startswith('#'))


def dependency_report(executable=None):
    executable = Path(executable) if executable is not None else _runtime_python_selection()[0]
    code = ('import importlib.metadata as m,json,sys; p=json.loads(sys.argv[1]); r={}; '
            '\nfor n,v in p.items():\n try: a=m.version(n)\n except m.PackageNotFoundError: a=None\n r[n]={"expected":v,"actual":a,"match":a==v}'
            '\nprint(json.dumps({"python":sys.executable,"version":list(sys.version_info[:3]),"implementation":sys.implementation.name,"packages":r}))')
    result = subprocess.run([str(executable), '-B', '-c', code, json.dumps(pins())],
                            text=True, capture_output=True, check=True, timeout=30)
    report = json.loads(result.stdout)
    report['ready'] = (report.pop('implementation') == 'cpython' and report['version'][:2] == [3, 12]
                       and all(x['match'] for x in report['packages'].values()))
    return report


def sample_report():
    items = [ ('http-server.bundle',462976,BUNDLE_SHA), ('http-server-LICENSE.txt',1124,LICENSE_SHA) ]
    report = []
    for name,size,digest in items:
        path = ROOT/'samples'/name
        info = path.lstat()
        valid = stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode) and info.st_size == size
        actual = file_hash(path) if valid else None
        report.append({'name':name,'bytes':info.st_size,'sha256':actual,'match':valid and actual == digest})
    return report


def git_path():
    executable = shutil.which('git')
    if not executable:
        raise RuntimeError('缺少Git。请先安装官方Git/发行版Git；本包不自动安装系统工具。')
    path = Path(executable).resolve(strict=True)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or not os.access(path, os.X_OK):
        raise RuntimeError('Git路径不满足现有产品的可信可执行文件要求：'+str(path))
    return path


def check():
    require_platform()
    executable, override = _runtime_python_selection()
    dependencies = dependency_report(executable)
    if override and not dependencies['ready']:
        raise RuntimeError('OPENGUARD_PYTHON 未满足 CPython 3.12 及固定依赖要求。')
    report = {'platform':platform.platform(),'python':str(executable),'dependencies':dependencies,
              'git':str(git_path()),'samples':sample_report(),'frontend_present':(ROOT/'web/index.html').is_file(),
              'model_required_for_scan':False,'model_check':'NOT_REQUESTED','storage':'fresh package runtime/ only',
              'public_acquisition':'DISABLED','automatic_qwen':'DISABLED'}
    report['ready'] = (report['dependencies']['ready'] and report['frontend_present']
                       and all(x['match'] for x in report['samples']))
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report['ready'] else 2


def setup(offline_wheelhouse=None):
    require_platform()
    private_dir(RUNTIME)
    for name in ('tmp','cache'):
        private_dir(RUNTIME/name)
    target = RUNTIME/'venv'
    if target.exists():
        if not (target/'pyvenv.cfg').is_file():
            raise RuntimeError('runtime/venv已存在且不是可识别虚拟环境；不覆盖。')
    else:
        venv.EnvBuilder(with_pip=True,symlinks=True).create(target)
    python = target/'bin/python'
    version=subprocess.run([str(python),'-c','import sys;print(".".join(map(str,sys.version_info[:2])))'],
                           capture_output=True,text=True,check=True,timeout=10).stdout.strip()
    if version!='3.12':raise RuntimeError('runtime/venv不是Python3.12，拒绝改装已有环境。')
    command = [str(python),'-m','pip','--disable-pip-version-check','install','--only-binary=:all:',
               '--retries','0','--timeout','30','--report',str(RUNTIME/'install-report.json'),
               '-r',str(ROOT/'deployment/requirements.lock')]
    if offline_wheelhouse:
        wh = Path(offline_wheelhouse).expanduser().resolve(strict=True)
        if not wh.is_dir():raise RuntimeError('wheelhouse必须为目录')
        command += ['--no-index','--find-links',str(wh)]
    else:
        command += ['--index-url','https://pypi.org/simple']
    install_env={k:v for k,v in os.environ.items() if not k.startswith('PIP_')}
    install_env.update({'PIP_CONFIG_FILE':os.devnull,'PIP_CACHE_DIR':str(RUNTIME/'cache/pip'),
                        'TMPDIR':str(RUNTIME/'tmp'),'PYTHONDONTWRITEBYTECODE':'1'})
    subprocess.run(command,check=True,cwd=ROOT,env=install_env)
    # Fixed source input is immutable at scan time; bytes have already been checked.
    if not all(x['match'] for x in sample_report()):raise RuntimeError('固定样例Hash不匹配')
    (ROOT/'samples/http-server.bundle').chmod(0o444)
    return check()


def parse_origin(origin):
    settings = deployment_settings()
    if origin == LOCAL_MODEL_ORIGIN or (settings.ollama_docker_host and origin == DOCKER_MODEL_ORIGIN):
        return urlsplit(origin)
    raise RuntimeError('模型地址只允许固定回环端点，或在双开关开启时显式指定 Docker 宿主机端点。')


def use_package_backend():
    sys.path.insert(0, str(APPLICATION / 'backend'))
    import app
    if not Path(app.__file__).resolve().is_relative_to(APPLICATION / 'backend'):
        raise RuntimeError('app模块来自包外源码，拒绝混用。')


def model_check(origin):
    value=parse_origin(origin)
    def get(path,limit):
        connection=http.client.HTTPConnection(value.hostname,value.port,timeout=5)
        try:
            connection.request('GET',path,headers={'Accept':'application/json'})
            response=connection.getresponse()
            if response.status!=200 or response.getheader('Location'):
                raise RuntimeError('本机模型身份GET失败：'+str(response.status))
            raw=response.read(limit+1)
            if len(raw)>limit:raise RuntimeError('模型身份响应超出上限')
            return json.loads(raw)
        finally:connection.close()
    if origin == DOCKER_MODEL_ORIGIN:
        use_package_backend()
        from app.ai import OllamaProvider
        provider = OllamaProvider(origin, docker_host=True)
        install_network_guard(origin)
        deadline = time.monotonic() + 5
        version = provider._request_json('/api/version', deadline=deadline, limit=4096)
        tags = provider._request_json('/api/tags', deadline=deadline, limit=262144)
    else:
        version=get('/api/version',4096);tags=get('/api/tags',262144)
    selected=[x for x in tags.get('models',[]) if isinstance(x,dict) and x.get('name')==MODEL_NAME]
    matches=(version.get('version')==OLLAMA_VERSION and len(selected)==1 and selected[0].get('digest')==MODEL_MANIFEST)
    report={'origin':origin,'ollama_expected':OLLAMA_VERSION,'ollama_actual':version.get('version'),
            'model':MODEL_NAME,'manifest_expected':MODEL_MANIFEST,'observed':selected,
            'weight_sha256_reference':MODEL_WEIGHT,'ready':matches,'generation_requests':0,
            'note':'只查询本机版本/标签，不下载、不生成、不启停模型；权重Hash是固定身份参考，本命令不读取模型权重。'}
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if matches else 2


def configure_runtime(model_origin):
    parse_origin(model_origin)
    settings = deployment_settings()
    docker_model = model_origin == DOCKER_MODEL_ORIGIN
    private_dir(RUNTIME)
    for name in ('tmp','cache','account-data'):
        private_dir(RUNTIME/name)
    # Do not inherit feature gates or fixed object IDs from a caller's old demo.
    for key in list(os.environ):
        if key.startswith('OPENGUARD_'):
            os.environ.pop(key,None)
    for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
        os.environ.pop(key,None)
    os.environ.update({
        'TMPDIR':str(RUNTIME/'tmp'),'XDG_CACHE_HOME':str(RUNTIME/'cache'),'PYTHONDONTWRITEBYTECODE':'1',
        'OPENGUARD_CONTAINER_MODE':'1' if settings.container_mode else '0',
        'OPENGUARD_ENABLE_AI':'0','OPENGUARD_OLLAMA_DOCKER_HOST':'1' if docker_model else '0',
        'OPENGUARD_ENABLE_PROFILE_METADATA':'0','OPENGUARD_ENABLE_EXTERNAL_SCANNERS':'0',
        'OPENGUARD_ENABLE_DURABLE_ZIP':'0','OPENGUARD_ENABLE_PROGRESS_EVENTS':'1',
        'OPENGUARD_ENABLE_ASSESSMENTS':'1','OPENGUARD_ENABLE_PUBLIC_GIT':'1',
        'OPENGUARD_ENABLE_REPORT_V2_1_1_WRITES':'1','OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES':'1',
        'OPENGUARD_ENABLE_P2':'1','OPENGUARD_P2_READONLY':'0','OPENGUARD_P2_DATA_SCOPE':'TEST_ONLY',
        'OPENGUARD_ENABLE_ASSISTANT':'1','OPENGUARD_ASSISTANT_ORIGIN':model_origin,
        'OPENGUARD_ASSISTANT_LOCK_PATH':str(RUNTIME/'assistant-model.lock'),
        'OPENGUARD_ENABLE_P2_CHAT':'0','OPENGUARD_ENABLE_P2_AI':'1',
        'OPENGUARD_P2_AI_USAGE_MODE':'continuous','OPENGUARD_P2_AI_INPUT_SCOPE':'bound_materials',
        'OPENGUARD_P2_AI_BUDGET_PATH':str(RUNTIME/'p2-ai-continuous.json'),
        'OPENGUARD_P2_ACTION_PLAN':'0',
        'OPENGUARD_P2_AI_V4_PLAN':'1',
        'OPENGUARD_P2_PUBLIC_SOURCE_ROOT':str(APPLICATION/'tests/fixtures/task33/is-number-7.0.0'),
        'OPENGUARD_P2_PUBLIC_SOURCE_PROFILE_SHA256':'1a097309a5f9f5e9a5e50bdf6e6f0cced30449753e41108f8dfd207c36dfb308',
        'OPENGUARD_OFFICIAL_SOURCE_AUTO':'0','OPENGUARD_OFFICIAL_JOBS_ENABLED':'0',
    })
    if settings.public_port is not None:
        os.environ['OPENGUARD_PUBLIC_PORT'] = str(settings.public_port)
    samples=sample_report()
    if not all(x['match'] for x in samples):raise RuntimeError('固定样例完整性检查失败')
    sample = ROOT / 'samples/http-server.bundle'
    if stat.S_IMODE(sample.stat().st_mode) != 0o444:
        sample.chmod(0o444)


def install_network_guard(model_origin):
    """Application-level Python guard; deliberately not an OS sandbox claim."""
    target = parse_origin(model_origin)
    targets = {('127.0.0.1', target.port)}
    docker_dns = None
    if model_origin == DOCKER_MODEL_ORIGIN:
        docker_dns = (target.hostname, target.port)
        # The connection audit receives a numeric socket address. Pin local
        # answers at startup so later DNS changes cannot broaden egress.
        gateway_addresses = set()
        for family, kind, protocol, _, address in socket.getaddrinfo(
            *docker_dns, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
        ):
            if (family, kind, protocol) != (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP):
                continue
            ip = ipaddress.IPv4Address(address[0])
            if (len(address) == 2 and address[1] == target.port
                    and (ip.is_loopback or any(ip in network for network in DOCKER_GATEWAY_NETWORKS))):
                gateway_addresses.add(address)
        if not gateway_addresses:
            raise RuntimeError('Docker 宿主机模型端点未解析为受支持的本地 IPv4 地址。')
        targets.update(gateway_addresses)

    def audit(event,args):
        if event=='socket.connect':
            address=args[1]
            if isinstance(address,tuple) and address in targets:return
            raise PermissionError('OpenGuard运行包只允许连接明确的本机Qwen地址，外部取证已关闭。')
        if event=='socket.getaddrinfo':
            host, port = args[:2]
            if docker_dns is not None and (host, port) == docker_dns:return
            try:allowed=host is None or ipaddress.ip_address(host).is_loopback
            except (ValueError,TypeError):allowed=host=='localhost'
            if not allowed:raise PermissionError('OpenGuard运行包禁止外部DNS。')
        if event in {'socket.gethostbyname', 'socket.gethostbyname_ex', 'socket.gethostbyaddr', 'socket.getnameinfo'}:
            raise PermissionError('OpenGuard运行包禁止未绑定模型端点的DNS查询。')
        if event == 'socket.sendto' or (event == 'socket.sendmsg' and args[1] is not None):
            raise PermissionError('OpenGuard运行包禁止向未连接的目标发送数据。')
    sys.addaudithook(audit)


def create_gateway(port,model_origin=LOCAL_MODEL_ORIGIN):
    """Composition entry for ASGI acceptance; no listener or model request here."""
    configure_runtime(model_origin)
    use_package_backend()
    from starlette.responses import Response,JSONResponse
    from app.api.main import create_default_app
    from app.ingestion.fixed_git_snapshot import FixedGitSnapshot
    from app.ingestion.git_stream import GitIngestionService
    from app.local_accounts import LocalAccountGateway
    profile=FixedGitSnapshot(bundle_path=ROOT/'samples/http-server.bundle',
        source_url='https://github.com/http-party/http-server',revision=REVISION,
        bundle_sha256=BUNDLE_SHA,bundle_size=462976,captured_at='2026-10-13T09:28:06.962574+00:00',
        capture_receipt_sha256='1b8cf6cdcb85778448b37eb838d395081a15bf378fe3a5ab37445d7d233d0045')
    dist=ROOT/'web'
    async def frontend(scope,receive,send):
        path=scope['path'].lstrip('/')
        if path=='healthz':
            return await JSONResponse({'status':'ok','data_scope':'TEST_ONLY','public_acquisition':'disabled',
                'automatic_qwen':'disabled','assistant':'explicit_local_only'})(scope,receive,send)
        target=(dist/path).resolve()
        if not target.is_relative_to(dist):return await Response(status_code=403)(scope,receive,send)
        if not path or path=='app' or path.startswith('app/') or path in {'login','register'}:
            target=dist/'index.html'
        if not target.is_file():return await Response(status_code=404)(scope,receive,send)
        headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-OpenGuard-Scope':'TEST_ONLY'}
        if target.name=='index.html':
            headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; media-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        return await Response(target.read_bytes(),media_type=mimetypes.guess_type(target.name)[0] or 'application/octet-stream',headers=headers)(scope,receive,send)
    origins=(f'http://127.0.0.1:{port}',f'http://localhost:{port}')
    public_port = deployment_settings().public_port
    if public_port is not None and public_port != port:
        origins += (f'http://127.0.0.1:{public_port}', f'http://localhost:{public_port}')
    os.environ['OPENGUARD_WEB_ORIGINS']=','.join(origins)
    return LocalAccountGateway(root=RUNTIME/'account-data',origins=origins,
        cookie_name='og_session_'+hashlib.sha256(str(ROOT).encode()).hexdigest()[:12],
        app_factory=lambda data:create_default_app(data_dir=data,report_v2_lazy=True,
            git_ingestion_factory=lambda workspace:GitIngestionService(workspace,snapshot=profile,git_executable=git_path())),
        frontend=frontend)


def serve(port,model_origin,*,host='127.0.0.1'):
    require_platform()
    validate_listener(host)
    parse_origin(model_origin)
    settings = deployment_settings()
    if not dependency_report(Path(sys.executable))['ready']:
        raise RuntimeError('当前解释器依赖不匹配；先运行setup或check，不使用旧候选的私有依赖。')
    import fcntl
    configure_runtime(model_origin)
    fd=os.open(RUNTIME/'server.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'r+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            sock.bind((host,port));sock.listen(2048)
            actual=sock.getsockname()[1]
            app=create_gateway(actual,model_origin)
            import uvicorn
            install_network_guard(model_origin)
            info={'pid':os.getpid(),'url':f'http://127.0.0.1:{actual}/','host':host,'port':actual,
                  'started_utc':utc(),'data_dir':str(RUNTIME/'account-data'),'source':'this unpacked package',
                  'data_scope':'TEST_ONLY','public_acquisition':'DISABLED','automatic_qwen':'DISABLED',
                  'assistant':'explicit user requests only; local identity checks retained','old_accounts_imported':False}
            (RUNTIME/'SERVER.json').write_text(json.dumps(info,ensure_ascii=False,indent=2)+'\n')
            print('READY '+info['url'],flush=True)
            print('首次使用请注册自己的账号。Ctrl+C只停止当前前台进程；runtime/保留。',flush=True)
            config = uvicorn.Config(app, host=host, port=actual, access_log=False, log_level='warning',
                                    timeout_graceful_shutdown=5 if settings.container_mode else None)
            # Uvicorn drains, restores the original handler, then re-raises
            # the signal. Translate that replay into the normal CLI exit path.
            original_term = signal.signal(signal.SIGTERM, signal.default_int_handler)
            try:
                uvicorn.Server(config).run(sockets=[sock])
            except KeyboardInterrupt:
                print('OpenGuard已停止，数据已保留。',flush=True)
            finally:
                signal.signal(signal.SIGTERM, original_term)


def build_frontend():
    require_platform()
    front=APPLICATION/'frontend'
    node=shutil.which('node')
    if not node:raise RuntimeError('重建前端需要已有Node；普通运行使用web/，不需要Node。')
    for rel in ['node_modules/typescript/bin/tsc','node_modules/vite/bin/vite.js']:
        if not (front/rel).is_file():raise RuntimeError('前端依赖缺失；先按锁文件pnpm install --frozen-lockfile。')
    env=dict(os.environ)
    env.update({'VITE_DATA_MODE':'api','VITE_API_BASE_URL':'/api/v1','VITE_P2_WORKBENCH':'1','VITE_ACCOUNT_AUTH':'1',
                'VITE_P2_AI_ANALYSIS':'1','VITE_OFFICIAL_SOURCE_AUTO':'0','VITE_REMEDIATION_READONLY':'1','VITE_PROGRESS_EVENTS':'1',
                'VITE_FIXED_GIT_SOURCE':'https://github.com/http-party/http-server','VITE_FIXED_GIT_REVISION':REVISION})
    subprocess.run([node,str(front/'node_modules/typescript/bin/tsc'),'--noEmit','-p',str(front/'tsconfig.json')],cwd=front,env=env,check=True)
    subprocess.run([node,str(front/'node_modules/vite/bin/vite.js'),'build','--outDir',str(ROOT/'web'),'--emptyOutDir'],cwd=front,env=env,check=True)


class _ScanArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse can quote user input, including an absolute path.
        self.exit(2, "ERROR: invalid_scan_arguments\n")


def _scan_selection(raw, allowed):
    if not raw:
        return ()
    values = {value.strip() for value in raw.split(",")}
    if not values <= allowed:
        raise ValueError("invalid_scan_selection")
    return tuple(sorted(values))


def _install_headless_scan_guard(*, allow_local_git=False):
    blocked = {
        "socket.bind", "socket.connect", "socket.connect_ex", "socket.sendto", "socket.sendmsg",
        "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex",
        "socket.gethostbyaddr", "socket.getnameinfo", "socket.listen", "socket.accept",
        "socket.sendfile", "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
        "os.fork", "os.forkpty", "os.spawn", "pty.spawn",
    }

    def audit(event, arguments):
        # Async internals may create an unnamed AF_UNIX socketpair; no
        # addressable sockets, name resolution or subprocesses are needed.
        if allow_local_git and event in {"subprocess.Popen", "os.posix_spawn"}:
            executable, argv = arguments[:2]
            if (executable == "/usr/bin/git" and len(argv) >= 10 and argv[1] == "-C"
                    and argv[9] in {"rev-parse", "diff", "ls-tree", "archive"}):
                return
        if event in blocked or (event == "socket.__new__" and arguments[1] != socket.AF_UNIX):
            raise PermissionError("headless_scan_network_or_process_denied")

    sys.addaudithook(audit)


def _scan_runtime_path(path):
    target = Path(os.path.abspath(path))
    runtime = ROOT / "runtime"
    if platform.system() != "Darwin":
        return target.is_relative_to(runtime)
    # macOS commonly resolves differently cased or canonically equivalent
    # names to the same directory. Reject those runtime aliases before I/O.
    key = lambda parts: tuple(normalize("NFC", part).casefold() for part in parts)
    parts = key(target.parts)
    if parts[:4] == ("/", "system", "volumes", "data"):
        parts = ("/", *parts[4:])
    return parts[:len(runtime.parts)] == key(runtime.parts)


def _scan_output_bytes(path, payload, *, published=None):
    destination = Path(os.path.abspath(path))
    if platform.system() == "Darwin" and destination.parts[1:2] in {("tmp",), ("var",)}:
        destination = Path("/private") / destination.relative_to("/")
    if destination == Path("/") or _scan_runtime_path(destination):
        raise ValueError("scan_output_path_rejected")
    package = ROOT.stat()
    identity = (package.st_dev, package.st_ino)

    def reject_runtime_member(directory, name):
        if normalize("NFC", name).casefold() == "runtime":
            owner = os.fstat(directory)
            if (owner.st_dev, owner.st_ino) == identity:
                raise ValueError("scan_output_path_rejected")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/", flags)
    try:
        for part in destination.parent.parts[1:]:
            reject_runtime_member(parent, part)
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        reject_runtime_member(parent, destination.name)
        name = ".openguard-" + os.urandom(12).hex() + ".tmp"
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(handle, "wb") as output:
                output.write(payload)
            if published is not None:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                published.append((os.dup(parent), destination.name, info))
            os.link(name, destination.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        finally:
            os.unlink(name, dir_fd=parent)
    finally:
        os.close(parent)


def _publish_reports(path, text, extra_path, extra_bytes):
    """Create both reports exclusively. Roll back only links created by this call."""
    published = []
    try:
        if extra_path is not None:
            _scan_output_bytes(extra_path, extra_bytes, published=published)
        if path is None:
            sys.stdout.write(text)
        else:
            _scan_output_bytes(path, text.encode("utf-8"), published=published)
    except (OSError, ValueError):
        for directory, name, info in reversed(published):
            try:
                live = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if os.path.samestat(info, live):
                    os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        raise
    finally:
        for directory, _, _ in published:
            os.close(directory)


def _scan_output(path, text):
    _scan_output_bytes(path, text.encode("utf-8"))


def _scan_python_ready():
    try:
        return all(importlib.metadata.version(name) == version for name, version in pins().items())
    except (ImportError, ValueError, OSError):
        return False


def _reexec_scan_with_runtime(raw_scan_args, *, subcommand="scan"):
    if os.environ.get("_OPENGUARD_SCAN_REEXEC") == "1":
        return

    venv_dir = RUNTIME / "venv"
    bin_dir = venv_dir / "bin"
    for directory in (RUNTIME, venv_dir, bin_dir):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            return
    # Compare the venv or executable parent, since bin/python commonly
    # resolves to the base interpreter and aliases may name the same venv.
    if Path(sys.prefix).samefile(venv_dir) or Path(sys.executable).parent.samefile(bin_dir):
        return
    config = (venv_dir / "pyvenv.cfg").lstat()
    if not stat.S_ISREG(config.st_mode) or config.st_mode & 0o022:
        return
    candidate = bin_dir / "python"
    entry = candidate.lstat()
    if not (stat.S_ISREG(entry.st_mode) or stat.S_ISLNK(entry.st_mode)):
        return
    owner = os.geteuid()
    if stat.S_ISREG(entry.st_mode) and (entry.st_uid != owner or entry.st_mode & 0o022):
        return
    target = candidate.resolve(strict=True).stat()
    if not stat.S_ISREG(target.st_mode) or not os.access(candidate, os.X_OK):
        return
    # A venv link to the same device and inode may inherit the host Python's
    # existing write bits. A different binary still requires a trusted owner
    # and neither group nor other write permission.
    same_base = os.path.samestat(target, Path(sys.executable).resolve(strict=True).stat())
    if not same_base and (target.st_uid not in {0, owner} or target.st_mode & 0o022):
        return

    reexec_env = {**os.environ, "_OPENGUARD_SCAN_REEXEC": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    executable = str(candidate)
    os.execve(executable, [executable, "-B", str(ROOT / "openguard.py"), subcommand, *raw_scan_args], reexec_env)


def _read_scan_document(raw_path, limit, loader, error_code):
    if raw_path is None:
        return None
    from app.headless_files import (
        HeadlessScanError, _absolute_path, _directory_identity, _is_package_runtime, _open_directory, _open_member,
    )

    try:
        path = Path(raw_path)
        if ".." in path.parts:
            raise ValueError
        absolute = _absolute_path(path)
        if not absolute.name or _scan_runtime_path(absolute):
            raise ValueError
        package = _directory_identity(ROOT.stat())
        with _open_directory(absolute.parent, protected_package=package) as directory:
            if _is_package_runtime(directory, absolute.name, package):
                raise ValueError
            info = os.stat(absolute.name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
                raise ValueError
            with _open_member(directory, absolute.name, info, is_directory=False) as fd:
                with os.fdopen(fd, "rb", closefd=False) as source:
                    raw = source.read(limit + 1)
                if len(raw) != info.st_size:
                    raise ValueError
        return loader(raw)
    except (ValueError, OSError, RecursionError, HeadlessScanError):
        raise HeadlessScanError(error_code) from None


def _run_headless_scan(args, raw_scan_args):
    if args.strict_baseline_context and args.baseline is None:
        print("ERROR: invalid_scan_arguments", file=sys.stderr)
        return 2
    try:
        uses = ("commercial", "distributed", "modified", "network_service")
        ai_uses = ("commercial", "training", "redistributed_assets", "distributed")
        selected = _scan_selection(args.usage, set(uses) | set(ai_uses))
        usage = {name:name in selected for name in uses}
        scan_usage = usage | {name:True for name in ("training","redistributed_assets") if name in selected}
        fail_on = _scan_selection(args.fail_on, {"conflict", "copyleft", "partial", "incompatible", "policy"})
        require_platform()
    except (ValueError, RuntimeError):
        print("ERROR: invalid_scan_arguments_or_platform. Use CPython 3.12 on macOS or Linux.", file=sys.stderr)
        return 2

    if not _scan_python_ready():
        try:
            _reexec_scan_with_runtime(raw_scan_args)
        except (OSError, RuntimeError):
            # Missing entries, invalid links and exec failures use the same
            # path-free guidance. Never create or repair the candidate here.
            pass
        print("ERROR: scan_requires_locked_python. Run openguard.py setup or use a CPython 3.12 "
              "environment with deployment/requirements.lock.", file=sys.stderr)
        return 2

    _install_headless_scan_guard()
    try:
        use_package_backend()
        from app.headless_scan import HeadlessScanError, scan_target
        from app.domain.usage import UsageDeclaration
        from app.baseline_diff import attach_baseline_diff, incremental_gate
        from app.baseline_input import MAX_BASELINE_FILE_BYTES, load_baseline_report
        from app.headless_scan_report import build_report, render_report
        from app.licenses.compatibility import normalize_target_license
        from app.policy.models import MAX_POLICY_FILE_BYTES, MAX_WAIVER_FILE_BYTES, load_policy_document, load_waiver_bundle
    except (ImportError, RuntimeError, ValueError, OSError):
        print("ERROR: headless_scan_backend_unavailable", file=sys.stderr)
        return 2
    try:
        try:
            normalized_target = normalize_target_license(args.target_license)
        except ValueError as error:
            raise HeadlessScanError("invalid_target_license") from error
        policy_document = _read_scan_document(args.policy, MAX_POLICY_FILE_BYTES, load_policy_document, "invalid_policy")
        waiver_bundle = _read_scan_document(args.waivers, MAX_WAIVER_FILE_BYTES, load_waiver_bundle, "invalid_waivers")
        baseline = _read_scan_document(args.baseline, MAX_BASELINE_FILE_BYTES, load_baseline_report, "invalid_baseline")
        case = scan_target(Path(args.target), usage=scan_usage, package_root=ROOT, single_root=args.single_root)
        document = build_report(
            case.run, input_kind=case.kind, input_name=case.name, input_sha256=case.sha256,
            excluded_dirs=case.excluded_dirs, usage=usage, license_files=case.license_files,
            fail_on=fail_on, skipped_entries=case.skipped_entries, target_license=normalized_target,
            organization_policy=policy_document, waivers=waiver_bundle, single_root=args.single_root,
            ai_usage=UsageDeclaration(**{name:True for name in ai_uses if name in selected}),
        )
        if baseline is not None:
            document = attach_baseline_diff(document, baseline)
            delta = document["baseline_diff"]
            if args.strict_baseline_context and document["context_warnings"]:
                raise HeadlessScanError("baseline_context_mismatch")
            policy = incremental_gate(baseline, document, delta)
            delta["gate"] = {"evaluation_scope": "incremental", "full_triggered": document["policy"]["triggered"],
                             "triggered": policy["triggered"]}
            document["policy"] = policy
        if args.format in {"cyclonedx", "spdx"}:
            from app.headless_scan_sarif import _package_version
            from app.sbom_export import SbomExportError, export_sbom

            try:
                text = export_sbom(
                    case.run, args.format, tool_version=_package_version(ROOT),
                    scan_mode="single-root" if args.single_root else "monorepo",
                ).decode("utf-8")
            except SbomExportError as error:
                raise HeadlessScanError(error.code) from None
        else:
            text = render_report(document, args.format, baseline_report=baseline)
        if args.output is None:
            sys.stdout.write(text)
        else:
            _scan_output(args.output, text)
        return document["policy"]["exit_code"]
    except HeadlessScanError as error:
        code = error.code
        if not (code and len(code) <= 100 and code.isascii() and code.replace("_", "").isalnum()):
            code = "headless_scan_failed"
    except FileExistsError:
        code = "scan_output_exists"
    except Exception:
        # Do not copy filesystem or parser exception messages to stderr.
        code = "headless_scan_failed"
    print("ERROR: " + code, file=sys.stderr)
    return 2


def change_report(args):
    from app.diff_gate import FAIL_ON, MAX_FILES_BYTES, diff_gate, parse_changed_files
    from app.licenses.compatibility import normalize_target_license
    from app.policy.models import MAX_POLICY_FILE_BYTES, MAX_WAIVER_FILE_BYTES, load_policy_document, load_waiver_bundle

    uses = ("commercial", "distributed", "modified", "network_service")
    selected = _scan_selection(args.usage, set(uses) | {"training", "redistributed_assets"})
    usage = {key: key in selected for key in uses}
    usage.update({key: True for key in ("training", "redistributed_assets") if key in selected})
    policy = _read_scan_document(args.policy or None, MAX_POLICY_FILE_BYTES, load_policy_document, "invalid_policy")
    waivers = _read_scan_document(args.waivers or None, MAX_WAIVER_FILE_BYTES, load_waiver_bundle, "invalid_waivers")
    paths = _read_scan_document(args.changed_files, MAX_FILES_BYTES, parse_changed_files, "invalid_changed_files")
    return diff_gate(
        Path(args.target), package_root=ROOT, base=args.base, head=args.head, changed_files=paths,
        usage=usage, target_license=normalize_target_license(args.target_license or None),
        policy=policy, waivers=waivers, fail_on=_scan_selection(args.fail_on, FAIL_ON),
        now=datetime.now(timezone.utc), single_root=args.single_root,
    )


def _run_diff_gate(args, raw_args):
    if bool(args.changed_files) == bool(args.base or args.head) or bool(args.base) != bool(args.head):
        print("ERROR: invalid_diff_arguments", file=sys.stderr)
        return 2
    if not _scan_python_ready():
        try:
            _reexec_scan_with_runtime(raw_args, subcommand="diff-gate")
        except (OSError, RuntimeError):
            pass
        print("ERROR: scan_requires_locked_python", file=sys.stderr)
        return 2
    _install_headless_scan_guard(allow_local_git=not args.changed_files)
    try:
        use_package_backend()
        from app.diff_gate import render_comment, render_diff_gate
        from app.headless_files import HeadlessScanError
    except (ImportError, RuntimeError, ValueError, OSError):
        print("ERROR: headless_scan_backend_unavailable", file=sys.stderr)
        return 2
    try:
        report = change_report(args).result
        comment = render_comment(report).encode() if args.pr_comment is not None else None
        _publish_reports(args.output, render_diff_gate(report, args.format), args.pr_comment, comment)
        return report["policy"]["exit_code"]
    except HeadlessScanError as exc:
        code = exc.code if exc.code.isascii() and exc.code.replace("_", "").isalnum() else "diff_gate_failed"
    except FileExistsError:
        code = "scan_output_exists"
    except (OSError, RuntimeError, ValueError, RecursionError):
        code = "diff_gate_failed"
    print("ERROR: " + code, file=sys.stderr)
    return 2


def _run_verification(args):
    _install_headless_scan_guard()
    try:
        use_package_backend()
        from app.cli import verify_bundle_command
        from app.headless_files import HeadlessScanError
    except (ImportError, OSError, RuntimeError):
        print("ERROR: verifier_unavailable", file=sys.stderr)
        return 2
    try:
        return verify_bundle_command(args, read_document=_read_scan_document, write_output=_scan_output, stdout=sys.stdout)
    except HeadlessScanError:
        code = "invalid_bundle_input"
    except FileExistsError:
        code = "scan_output_exists"
    except (OSError, ValueError):
        code = "scan_output_path_rejected"
    print("ERROR: " + code, file=sys.stderr)
    return 2


def _run_headless_bundle(args, raw_args):
    if args.strict_baseline_context and args.baseline is None:
        print("ERROR: invalid_scan_arguments", file=sys.stderr)
        return 2
    try:
        uses = ("commercial", "distributed", "modified", "network_service")
        ai_uses = ("commercial", "training", "redistributed_assets", "distributed")
        selected = _scan_selection(args.usage, set(uses) | set(ai_uses))
        usage = {name: name in selected for name in uses}
        scan_usage = usage | {name: True for name in ("training", "redistributed_assets") if name in selected}
        require_platform()
    except (ValueError, RuntimeError):
        print("ERROR: invalid_scan_arguments_or_platform. Use CPython 3.12 on macOS or Linux.", file=sys.stderr)
        return 2

    if not _scan_python_ready():
        try:
            _reexec_scan_with_runtime(raw_args, subcommand="bundle")
        except (OSError, RuntimeError):
            pass
        print("ERROR: scan_requires_locked_python. Run openguard.py setup or use a CPython 3.12 "
              "environment with deployment/requirements.lock.", file=sys.stderr)
        return 2

    _install_headless_scan_guard()
    try:
        use_package_backend()
        from app.headless_scan import HeadlessScanError, scan_target
        from app.domain.usage import UsageDeclaration
        from app.baseline_diff import attach_baseline_diff
        from app.baseline_input import MAX_BASELINE_FILE_BYTES, load_baseline_report
        from app.distribution_bundle import build_distribution_bundle_zip
        from app.headless_scan_report import build_report
        from app.headless_scan_sarif import _package_version
        from app.licenses.compatibility import normalize_target_license
        from app.policy.models import MAX_POLICY_FILE_BYTES, MAX_WAIVER_FILE_BYTES, load_policy_document, load_waiver_bundle
        from app.sbom_export import SbomExportError
    except (ImportError, RuntimeError, ValueError, OSError):
        print("ERROR: headless_scan_backend_unavailable", file=sys.stderr)
        return 2
    try:
        try:
            normalized_target = normalize_target_license(args.target_license)
        except ValueError as error:
            raise HeadlessScanError("invalid_target_license") from error
        policy_document = _read_scan_document(args.policy, MAX_POLICY_FILE_BYTES, load_policy_document, "invalid_policy")
        waiver_bundle = _read_scan_document(args.waivers, MAX_WAIVER_FILE_BYTES, load_waiver_bundle, "invalid_waivers")
        baseline = _read_scan_document(args.baseline, MAX_BASELINE_FILE_BYTES, load_baseline_report, "invalid_baseline")
        case = scan_target(Path(args.target), usage=scan_usage, package_root=ROOT, single_root=args.single_root)
        document = build_report(
            case.run, input_kind=case.kind, input_name=case.name, input_sha256=case.sha256,
            excluded_dirs=case.excluded_dirs, usage=usage, license_files=case.license_files,
            fail_on=(), skipped_entries=case.skipped_entries, target_license=normalized_target,
            organization_policy=policy_document, waivers=waiver_bundle, single_root=args.single_root,
            ai_usage=UsageDeclaration(**{name: True for name in ai_uses if name in selected}),
        )
        if baseline is not None:
            document = attach_baseline_diff(document, baseline)
            if args.strict_baseline_context and document["context_warnings"]:
                raise HeadlessScanError("baseline_context_mismatch")
        try:
            archive_bytes, manifest = build_distribution_bundle_zip(
                case.run,
                document,
                tool_version=_package_version(ROOT),
                scan_mode="single-root" if args.single_root else "monorepo",
                license_files=case.license_files,
                baseline_report=baseline,
            )
        except SbomExportError as error:
            raise HeadlessScanError(error.code) from None
        _scan_output_bytes(args.output, archive_bytes)
        summary_out = {
            "schema_version": manifest["schema_version"],
            "release_readiness": manifest["release_readiness"],
            "blocking_reasons": manifest["blocking_reasons"],
            "review_reasons": manifest["review_reasons"],
            "members_count": len(manifest["members"]) + 2,
            "archive_bytes": len(archive_bytes),
            "archive_sha256": hashlib.sha256(archive_bytes).hexdigest(),
        }
        sys.stdout.write(json.dumps(summary_out, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        if args.fail_on_blocked and manifest["release_readiness"] == "BLOCKED":
            return 1
        return 0
    except HeadlessScanError as error:
        code = error.code
        if not (code and len(code) <= 100 and code.isascii() and code.replace("_", "").isalnum()):
            code = "headless_bundle_failed"
    except FileExistsError:
        code = "scan_output_exists"
    except Exception:
        code = "headless_bundle_failed"
    print("ERROR: " + code, file=sys.stderr)
    return 2


def _reject_json_constant(token: str):
    raise ValueError(f"invalid_json_constant:{token}")


def _load_portfolio_manifest(raw: bytes) -> list[dict]:
    data = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list) or not data["projects"]:
        raise ValueError("invalid_portfolio_manifest")
    items = []
    for entry in data["projects"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            raise ValueError("invalid_portfolio_manifest")
        raw_p = entry["path"].strip()
        if ".." in Path(raw_p).parts or "\\" in raw_p or "\x00" in raw_p:
            raise ValueError("invalid_portfolio_manifest")
        name = entry.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise ValueError("invalid_portfolio_manifest")
        items.append({
            "path": raw_p,
            "name": name.strip() if name else None,
            "target_license": entry.get("target_license"),
        })
    return items


def _load_portfolio_report_json(raw: bytes) -> dict:
    data = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    if not isinstance(data, dict) or data.get("schema_version") != "openguard-cli-scan/3":
        raise ValueError("invalid_portfolio_report")
    if not isinstance(data.get("scan"), dict) or not isinstance(data.get("input"), dict):
        raise ValueError("invalid_portfolio_report")
    return data


def _task_format(args):
    if not args.export_tasks:
        if args.tasks_format:
            raise ValueError("tasks_output_required")
        return None
    if args.output and os.path.abspath(args.output) == os.path.abspath(args.export_tasks):
        raise ValueError("duplicate_output")
    if args.tasks_format:
        return args.tasks_format
    extension = Path(args.export_tasks).suffix.casefold()
    if extension not in {".csv", ".md", ".json"}:
        raise ValueError("invalid_task_format")
    return {".csv": "csv", ".md": "markdown", ".json": "json"}[extension]


def _run_headless_portfolio(args, raw_args):
    try:
        tasks_format = _task_format(args)
        if not 1 <= args.expiring_within <= 365:
            raise ValueError("invalid_expiring_within")
        uses = ("commercial", "distributed", "modified", "network_service")
        ai_uses = ("commercial", "training", "redistributed_assets", "distributed")
        selected = _scan_selection(args.usage, set(uses) | set(ai_uses))
        usage = {name: name in selected for name in uses}
        scan_usage = usage | {name: True for name in ("training", "redistributed_assets") if name in selected}
        fail_on = _scan_selection(args.fail_on, {"blocked", "conflict", "copyleft", "partial", "incompatible", "policy"})
        require_platform()
    except (ValueError, RuntimeError):
        print("ERROR: invalid_scan_arguments_or_platform. Use CPython 3.12 on macOS or Linux.", file=sys.stderr)
        return 2

    if not args.targets and not args.manifest and not args.reports:
        print("ERROR: invalid_scan_arguments", file=sys.stderr)
        return 2

    if not _scan_python_ready():
        try:
            _reexec_scan_with_runtime(raw_args, subcommand="portfolio")
        except (OSError, RuntimeError):
            pass
        print("ERROR: scan_requires_locked_python. Run openguard.py setup or use a CPython 3.12 "
              "environment with deployment/requirements.lock.", file=sys.stderr)
        return 2

    _install_headless_scan_guard()
    try:
        use_package_backend()
        from app.headless_scan import HeadlessScanError, scan_target
        from app.domain.usage import UsageDeclaration
        from app.headless_scan_report import build_report
        from app.licenses.compatibility import normalize_target_license
        from app.policy.models import MAX_POLICY_FILE_BYTES, MAX_WAIVER_FILE_BYTES, load_policy_document, load_waiver_bundle
        from app.portfolio_trends import remediation_tasks, render_tasks, snapshot, waiver_radar
        from app.portfolio_compliance import (
            MAX_PORTFOLIO_MANIFEST_BYTES,
            MAX_PORTFOLIO_PROJECTS,
            MAX_PORTFOLIO_REPORT_BYTES,
            aggregate_portfolio,
            render_portfolio_markdown,
            render_portfolio_sarif,
            summarize_project_report,
        )
    except (ImportError, RuntimeError, ValueError, OSError):
        print("ERROR: headless_scan_backend_unavailable", file=sys.stderr)
        return 2
    try:
        try:
            normalized_target = normalize_target_license(args.target_license)
        except ValueError as error:
            raise HeadlessScanError("invalid_target_license") from error
        policy_document = _read_scan_document(args.policy, MAX_POLICY_FILE_BYTES, load_policy_document, "invalid_policy")
        waiver_bundle = _read_scan_document(args.waivers, MAX_WAIVER_FILE_BYTES, load_waiver_bundle, "invalid_waivers")

        scan_specs: list[dict] = []
        for raw_target in args.targets:
            scan_specs.append({"path": raw_target, "name": None, "target_license": None})
        if args.manifest is not None:
            manifest_items = _read_scan_document(
                args.manifest, MAX_PORTFOLIO_MANIFEST_BYTES, _load_portfolio_manifest, "invalid_portfolio_manifest",
            )
            manifest_parent = Path(os.path.abspath(args.manifest)).parent
            for item in manifest_items:
                p = Path(item["path"])
                resolved = str(p if p.is_absolute() else (manifest_parent / p))
                scan_specs.append({
                    "path": resolved,
                    "name": item["name"],
                    "target_license": item["target_license"],
                })

        report_paths = list(args.reports or ())
        if len(scan_specs) + len(report_paths) > MAX_PORTFOLIO_PROJECTS:
            raise HeadlessScanError("portfolio_project_limit_exceeded")

        entries: list[dict] = []
        reports_by_key: dict[str, dict] = {}
        local_scan_ids = {}
        ai_usage_obj = UsageDeclaration(**{name: True for name in ai_uses if name in selected})

        for idx, spec in enumerate(scan_specs, 1):
            try:
                spec_target = normalize_target_license(spec["target_license"]) if spec["target_license"] else normalized_target
            except ValueError as error:
                raise HeadlessScanError("invalid_target_license") from error
            case = scan_target(Path(spec["path"]), usage=scan_usage, package_root=ROOT, single_root=args.single_root)
            doc = build_report(
                case.run, input_kind=case.kind, input_name=spec["name"] or case.name, input_sha256=case.sha256,
                excluded_dirs=case.excluded_dirs, usage=usage, license_files=case.license_files,
                fail_on=(), skipped_entries=case.skipped_entries, target_license=spec_target,
                organization_policy=policy_document, waivers=waiver_bundle, single_root=args.single_root,
                ai_usage=ai_usage_obj,
            )
            pname = spec["name"] or case.name
            pkey = f"local-{idx}"
            entry = summarize_project_report(doc, project_key=pkey, project_name=pname, source_type=case.kind)
            entries.append(entry)
            reports_by_key[entry["project_key"]] = doc
            local_scan_ids[entry["project_key"]] = case.run.id

        for idx, rpath in enumerate(report_paths, 1):
            doc = _read_scan_document(rpath, MAX_PORTFOLIO_REPORT_BYTES, _load_portfolio_report_json, "invalid_portfolio_report")
            pname = str((doc.get("input") or {}).get("name") or f"report-{idx}")
            pkey = f"report-{idx}"
            entry = summarize_project_report(
                doc,
                project_key=pkey,
                project_name=pname,
                source_type=str((doc.get("input") or {}).get("kind") or "report"),
            )
            entries.append(entry)
            reports_by_key[entry["project_key"]] = doc

        portfolio = aggregate_portfolio(entries, dedup_mode="all_scans", fail_on=fail_on)
        task_bytes = None
        if tasks_format or args.waivers:
            history = [
                snapshot({**entry, "scan_id": local_scan_ids.get(entry["project_key"])},
                         reports_by_key[entry["project_key"]])
                for entry in entries
            ]
            radar = waiver_radar(history, waiver_bundle, within_days=args.expiring_within)
            if args.waivers:
                portfolio["waivers_expiring"] = radar
            if tasks_format:
                tasks = remediation_tasks(history, radar)
                task_bytes = render_tasks(tasks, tasks_format)
        if args.format == "markdown":
            text = render_portfolio_markdown(portfolio)
        elif args.format == "sarif":
            text = render_portfolio_sarif(portfolio, reports_by_key)
        else:
            text = json.dumps(portfolio, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        _publish_reports(args.output, text, args.export_tasks, task_bytes)
        return portfolio["policy"]["exit_code"]
    except HeadlessScanError as error:
        code = error.code
        if not (code and len(code) <= 100 and code.isascii() and code.replace("_", "").isalnum()):
            code = "headless_portfolio_failed"
    except FileExistsError:
        code = "scan_output_exists"
    except Exception:
        code = "headless_portfolio_failed"
    print("ERROR: " + code, file=sys.stderr)
    return 2


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser_class = _ScanArgumentParser if arguments[:1] in (['scan'], ['bundle'], ['portfolio'], ['verify-bundle'], ['diff-gate']) else argparse.ArgumentParser
    parser = parser_class(description='OpenGuard包内独立TEST_ONLY部署，不接入旧业务数据。')
    sub=parser.add_subparsers(dest='command',required=True)
    setup_parser=sub.add_parser('setup',help='创建包内私有venv并安装固定依赖')
    setup_parser.add_argument('--offline-wheelhouse')
    sub.add_parser('check',help='只读检查平台、精确依赖、样例和前端；不连接模型')
    model=sub.add_parser('model-check',help='只查询本机Ollama身份，不生成')
    model.add_argument('--origin',default=LOCAL_MODEL_ORIGIN)
    for command in ('start','serve'):
        start=sub.add_parser(command,help='前台启动；容器模式允许在容器内监听所有 IPv4 接口')
        start.add_argument('--port',type=int,default=0)
        start.add_argument('--host',default='127.0.0.1')
        start.add_argument('--model-origin',default=LOCAL_MODEL_ORIGIN)
    sub.add_parser('build',help='开发可选：用已有锁定前端依赖重建web/')
    sub.add_parser('self-test',help='新建隔离TEST_ONLY数据，实际验证扫描、用途、材料和导出；不调用模型')
    scan = sub.add_parser('scan', help='离线扫描本地项目目录或 ZIP')
    scan.add_argument('target')
    scan.add_argument('--format', choices=('text', 'json', 'markdown', 'sarif', 'cyclonedx', 'spdx'), default='text')
    scan.add_argument('--output')
    scan.add_argument('--usage', default='')
    scan.add_argument('--fail-on', default='')
    scan.add_argument('--baseline', metavar='JSON', help='Compare against a previous local scan JSON report.')
    scan.add_argument('--strict-baseline-context', action='store_true', help='Reject comparisons with different scan contexts.')
    scan.add_argument('--single-root', action='store_true', help='Scan only manifests at the input root.')
    scan.add_argument('--target-license', default=None)
    scan.add_argument('--policy', metavar='JSON', help='本地组织策略文件')
    scan.add_argument('--waivers', metavar='JSON', help='工作台导出的本地豁免清单')
    diff = sub.add_parser('diff-gate', help='离线比较 Git 提交或按路径清单核对受影响的风险')
    diff.add_argument('target', metavar='REPO')
    diff.add_argument('--base', metavar='REF')
    diff.add_argument('--head', metavar='REF')
    diff.add_argument('--changed-files', metavar='FILE')
    diff.add_argument('--format', choices=('text', 'json', 'markdown'), default='text')
    diff.add_argument('--output', metavar='FILE')
    diff.add_argument('--pr-comment', metavar='FILE')
    diff.add_argument('--target-license')
    diff.add_argument('--usage', default='')
    diff.add_argument('--fail-on', default='blocked')
    diff.add_argument('--policy', metavar='JSON')
    diff.add_argument('--waivers', metavar='JSON')
    diff.add_argument('--single-root', action='store_true')
    verify = sub.add_parser('verify-bundle', help='离线检查九份分发材料与就绪结论')
    verify.add_argument('bundle', metavar='ZIP')
    verify.add_argument('--format', choices=('text', 'json'), default='text')
    verify.add_argument('--strict', action='store_true', help='阻断风险或缺少上游全文时返回 1')
    verify.add_argument('--output', metavar='FILE', help='独占新建校验结果文件')
    bundle = sub.add_parser('bundle', help='离线生成确定性合规分发归档包 ZIP')
    bundle.add_argument('target')
    bundle.add_argument('--output', required=True, metavar='ZIP', help='输出合规分发归档包 ZIP 路径')
    bundle.add_argument('--usage', default='')
    bundle.add_argument('--baseline', metavar='JSON', help='Compare against a previous local scan JSON report.')
    bundle.add_argument('--strict-baseline-context', action='store_true', help='Reject comparisons with different scan contexts.')
    bundle.add_argument('--single-root', action='store_true', help='Scan only manifests at the input root.')
    bundle.add_argument('--target-license', default=None)
    bundle.add_argument('--policy', metavar='JSON', help='本地组织策略文件')
    bundle.add_argument('--waivers', metavar='JSON', help='工作台导出的本地豁免清单')
    bundle.add_argument('--fail-on-blocked', action='store_true', help='若归档结论为 BLOCKED 则返回退出码 1')
    portfolio = sub.add_parser('portfolio', help='离线多项目组合合规治理与聚合报告')
    portfolio.add_argument('targets', nargs='*')
    portfolio.add_argument('--export-tasks', metavar='FILE', help='独占新建 .json、.md 或 .csv 整改清单')
    portfolio.add_argument('--tasks-format', choices=('json', 'markdown', 'csv'))
    portfolio.add_argument('--expiring-within', type=int, default=30, metavar='DAYS')
    portfolio.add_argument('--manifest', metavar='JSON', help='项目组合清单 JSON 文件')
    portfolio.add_argument('--reports', nargs='*', default=[], metavar='JSON', help='汇总既有 openguard-cli-scan/3 报告 JSON')
    portfolio.add_argument('--format', choices=('json', 'markdown', 'sarif'), default='json')
    portfolio.add_argument('--output')
    portfolio.add_argument('--usage', default='')
    portfolio.add_argument('--fail-on', default='')
    portfolio.add_argument('--single-root', action='store_true', help='Scan only manifests at each input root.')
    portfolio.add_argument('--target-license', default=None)
    portfolio.add_argument('--policy', metavar='JSON', help='本地组织策略文件')
    portfolio.add_argument('--waivers', metavar='JSON', help='工作台导出的本地豁免清单')
    args=parser.parse_args(arguments)
    if args.command == 'scan':
        return _run_headless_scan(args, arguments[1:])
    if args.command == 'diff-gate':
        return _run_diff_gate(args, arguments[1:])
    if args.command == 'verify-bundle':
        return _run_verification(args)
    if args.command == 'bundle':
        return _run_headless_bundle(args, arguments[1:])
    if args.command == 'portfolio':
        return _run_headless_portfolio(args, arguments[1:])
    try:
        deployment_settings()
        if args.command=='setup':return setup(args.offline_wheelhouse)
        if args.command=='check':return check()
        if args.command=='model-check':return model_check(args.origin)
        if args.command=='build':build_frontend();return 0
        if args.command=='self-test':
            require_platform()
            from deployment.selftest import main as selftest_main
            return selftest_main(ROOT, runtime_python())
        if not 0<=args.port<=65535:raise RuntimeError('端口必须在0–65535之间，0选择新空闲端口。')
        require_platform()
        validate_listener(args.host)
        parse_origin(args.model_origin)
        if args.command=='start':
            target=runtime_python()
            if Path(sys.executable).absolute()!=target.absolute():
                os.execv(str(target),[str(target),'-B',str(ROOT/'openguard.py'),'serve','--port',str(args.port),
                                       '--host',args.host,'--model-origin',args.model_origin])
        serve(args.port,args.model_origin,host=args.host)
        return 0
    except (RuntimeError,ValueError,OSError,http.client.HTTPException,subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
        print('ERROR: '+str(exc),file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
