"""Start or check the existing local AgentArts stack without replacing listeners.

Use start-agentarts.ps1 to load the per-user encrypted plugin key. This module
does not buy resources, deploy a cloud runtime, or change ngrok configuration.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx

from careguide.service_identity import ROOT, identity
from scripts.private_config import load_config


DEFAULT_TUNNEL_URL = 'https://framing-starch-tartar.ngrok-free.dev'


class StartupError(RuntimeError):
    """A user-facing error that never contains credentials or HTTP bodies."""


@contextmanager
def startup_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise StartupError('另一个启动检查正在运行，请等待它完成后重试。') from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def launch_process(command, env, log_path):
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
             | subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else 0
    with log_path.open('ab') as log:
        return subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                creationflags=flags, start_new_session=os.name != 'nt')


def process_alive(pid):
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87  # Unknown/denied means do not duplicate.
        try:
            code = wintypes.DWORD()
            return not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX-only existence check; never use on Windows.
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def ensure_service(name, port, command, env, logs, probe, *, check_only, timeout=60):
    pending = logs / f'{name}.pending-pid'
    if port_open(port):
        if probe():
            pending.unlink(missing_ok=True)
            print(f'{name}：已运行，复用现有服务（{port}）。')
            return 'reused'
        raise StartupError(f'{port} 已被占用，但不是当前项目的健康服务，或密钥/代码版本不一致。'
                           '未停止任何已有程序；请检查原窗口并正常退出旧服务。')
    if check_only:
        raise StartupError(f'{name} 未运行（{port}）；本次仅检查，没有启动进程。')
    if pending.exists():
        try:
            text = pending.read_text(encoding='ascii').strip()
            pid = int(text)
            if not 0 < pid <= 0xFFFFFFFF:
                raise ValueError('Invalid pending PID')
        except (OSError, UnicodeError, ValueError) as exc:
            raise StartupError(f'{name} 上次启动记录无法核验，未重复启动。请核对 {pending}。') from exc
        if process_alive(pid):
            raise StartupError(f'{name} 上次启动的进程仍在运行（PID {pid}），尚未就绪；'
                               '未重复启动，请稍后仅检查状态或查看日志。')
        pending.unlink()
    log_path = logs / f'{name}.log'
    process = launch_process(command, env, log_path)
    pending.write_text(str(process.pid), encoding='ascii')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pending.unlink(missing_ok=True)
            raise StartupError(f'{name} 启动失败，请查看本机日志 {log_path}。不要公开包含私密配置的日志。')
        if probe():
            pending.unlink(missing_ok=True)
            print(f'{name}：启动成功（{port}），PID {process.pid}。')
            return 'started'
        time.sleep(0.4)
    # Windows' virtualenv launcher may own another Python process. Killing only
    # the launcher cannot prove the server exited; preserve it for diagnosis.
    raise StartupError(f'{name} 未在规定时间内就绪，进程可能仍在初始化。'
                       f'没有重复启动或强制结束进程；请查看 {log_path}，稍后仅检查状态。')


def get_json(url, headers=None):
    try:
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def healthy_service(url, service, headers=None):
    data = get_json(url, headers)
    return (isinstance(data, dict) and data.get('status') == 'ok'
            and data.get('identity') == identity(service))


def tunnel_environment(parent):
    # Do not pass application credentials or proxy settings to the tunnel agent.
    allowed = {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP',
               'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'ALLUSERSPROFILE',
               'HOMEDRIVE', 'HOMEPATH', 'SYSTEMDRIVE', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
               'PROGRAMW6432', 'OS', 'PROCESSOR_ARCHITECTURE', 'NGROK_AUTHTOKEN'}
    return {key: value for key, value in parent.items()
            if key.upper() in allowed}


def validate_tunnel_url(url):
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == 'https' and parsed.hostname
                 and parsed.hostname.endswith(('.ngrok-free.dev', '.ngrok.app', '.ngrok-free.app'))
                 and not parsed.username and not parsed.password and parsed.port is None
                 and parsed.path in {'', '/'} and not parsed.query and not parsed.fragment
                 and not any(ord(c) < 33 for c in url))
    except ValueError:
        valid = False
    if not valid:
        raise StartupError('隧道地址必须是现有 ngrok HTTPS 域名根地址，不得包含账号、端口或路径。')
    return url.rstrip('/')


def matching_tunnel(data, expected):
    if not isinstance(data, dict) or not isinstance(data.get('tunnels'), list):
        return False
    for tunnel in data['tunnels']:
        if not isinstance(tunnel, dict):
            continue
        config = tunnel.get('config')
        if (tunnel.get('public_url') == expected and isinstance(config, dict)
                and config.get('inspect') is False
                and config.get('addr') in {'http://127.0.0.1:8029', 'http://localhost:8029',
                                          '127.0.0.1:8029', 'localhost:8029'}):
            return True
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-file', type=Path, default=ROOT / '.env')
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--tunnel', action='store_true')
    parser.add_argument('--tunnel-url', default=DEFAULT_TUNNEL_URL)
    args = parser.parse_args(argv)
    logs = ROOT / 'logs' / 'agentarts-startup'
    try:
        with startup_lock(logs / 'startup.lock'):
            if not args.config_file.is_file():
                raise StartupError('未找到指定的后端配置文件，请使用 --config-file 指定已有配置。')
            # The wrapper's explicit plugin key takes precedence over backend config.
            plugin_key = os.environ.get('CAREGUIDE_AGENTARTS_KEY', '')
            load_config(args.config_file)
            if plugin_key:
                os.environ['CAREGUIDE_AGENTARTS_KEY'] = plugin_key
            key = os.environ.get('CAREGUIDE_AGENTARTS_KEY', '').strip()
            if not key or key.startswith('YOUR_'):
                raise StartupError('插件密钥尚未配置。请使用 start-agentarts.ps1 读取本机加密密钥。')
            os.environ['CAREGUIDE_AGENTARTS_KEY'] = key
            expected = validate_tunnel_url(args.tunnel_url) if args.tunnel else None
            ngrok = shutil.which('ngrok') if args.tunnel else None
            if args.tunnel and not ngrok:
                raise StartupError('未找到已安装的 ngrok；没有启动新服务，请先检查安装。')
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'utf-8'
            env['PYTHONUTF8'] = '1'
            ensure_service('backend', 8010, [sys.executable, '-m', 'uvicorn',
                'careguide.api:app', '--host', '127.0.0.1', '--port', '8010'],
                env, logs, lambda: healthy_service('http://127.0.0.1:8010/health', 'careguide-backend'),
                check_only=args.check_only)
            headers = {'X-CareGuide-Key': key}
            ensure_service('gateway', 8029, [sys.executable, '-m', 'uvicorn',
                'careguide.agentarts_registration:app', '--host', '127.0.0.1', '--port', '8029'],
                env, logs, lambda: healthy_service('http://127.0.0.1:8029/health',
                                                  'careguide-agentarts', headers),
                check_only=args.check_only)
            health = get_json('http://127.0.0.1:8010/health')
            integrations = health.get('integrations', {}) if isinstance(health, dict) else {}
            if not integrations.get('amap', {}).get('configured'):
                raise StartupError('本地服务已运行，但高德服务密钥未配置；未启动公网隧道。')
            knowledge = integrations.get('knowledge', {})
            if knowledge.get('status') != 'ok':
                raise StartupError('本地服务已运行，但知识服务尚未就绪；未启动公网隧道。')
            if args.tunnel:
                ensure_service('ngrok', 4040, [ngrok, 'http', 'http://127.0.0.1:8029',
                    '--url', expected, '--inspect=false', '--log', 'stdout', '--log-format', 'json'],
                    tunnel_environment(env), logs,
                    lambda: matching_tunnel(get_json('http://127.0.0.1:4040/api/tunnels'), expected),
                    check_only=args.check_only, timeout=30)
                if not healthy_service(expected + '/health', 'careguide-agentarts',
                                       {**headers, 'ngrok-skip-browser-warning': 'true'}):
                    raise StartupError('本地服务正常，但公网鉴权检查未通过；不要将其记录为手机验收通过。')
                print(f'公网插件连通性检查通过：{expected}。这不是手机聊天网址。')
            print('本地启动检查通过；没有调用聊天模型、创建云资源或更新已提交材料。')
            if not args.tunnel:
                print('本次未检查公网隧道；需要接入 AgentArts 时添加 -Tunnel。')
            return 0
    except (StartupError, OSError, ValueError):
        # OS/config exceptions may contain private file data; print only known safe errors.
        exc = sys.exc_info()[1]
        print(f'启动未完成：{exc if isinstance(exc, StartupError) else "本机配置或进程操作失败，请检查配置文件与日志目录权限。"}',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure:
            reconfigure(encoding='utf-8')
    raise SystemExit(main())
